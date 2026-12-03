"""Bulk world sync from LIVE Wikidata (WDQS SPARQL) into public.* — the RECOMMENDED
bulk path (the parquet dump behind import_dump.py is a subset missing major cities).

Fills the same public tables init.sql creates (settlement / country / admin /
continent / currency / element / timezone / entity_label), so the downstream
build_world.py + build_words.py transforms work unchanged.

WDQS returns small JSON (KB-MB), so this runs anywhere with network access.
Settlements are pulled in global population bands (descending); a band that is
too heavy for WDQS's 60s timeout is bisected by population; the low-population
long tail is pulled per-country (the P17 index keeps each query bounded).

Run (after `psql -f db/init.sql`):
  export KB_PG_HOST=... KB_PG_PASSWORD=...        # see db/sync/_conn.py
  python db/sync/sync_wikidata.py --reset               # full (pop>=1000), hours
  python db/sync/sync_wikidata.py --reset --high-only   # fast seed (pop>=100000), ~minutes
  python db/sync/sync_wikidata.py --regions             # only each settlement's region (sync_regions), ~45 minutes
  python -m db.sync.sync_wikidata --names [--apply]     # only name the stored settlements that carry their id as name
"""
from __future__ import annotations
import argparse
import collections
import json
import time
import unicodedata
import urllib.parse
import urllib.request

try:
    from import_dump import connect, upsert, ensure_schema, _CONTINENT   # run as a script from db/sync
except ImportError:
    from .import_dump import connect, upsert, ensure_schema, _CONTINENT  # imported as a package module

UA = "prereasoner-db-sync/1.0 (https://github.com/ManiDoraisamy/prereasoner-data; support@guesswork.co)"
ENDPOINT = "https://query.wikidata.org/sparql"
API = "https://www.wikidata.org/w/api.php"
# An item's name is its English label, else its language-neutral one: Wikidata keeps a name every language writes
# alike under ``mul`` and drops the English copy, so a read of English alone finds no name for Bradford (Q22905).
NAME_LANGUAGES = ("en", "mul")


def wdqs(query, timeout=58, retries=4):
    """POST a SPARQL query, return list of binding dicts. Retry (with backoff) on 429/5xx/network."""
    data = urllib.parse.urlencode({"query": query, "format": "json"}).encode()
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(ENDPOINT, data=data, headers={
                "User-Agent": UA, "Accept": "application/sparql-results+json",
                "Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)["results"]["bindings"]
        except Exception as e:                       # noqa: BLE001
            last = e
            if attempt == retries - 1:
                break
            wait = min(45, 5 * (attempt + 1) ** 2)
            print(f"    WDQS retry {attempt+1}/{retries} ({getattr(e,'code',None) or type(e).__name__}) wait {wait}s", flush=True)
            time.sleep(wait)
    raise last


def V(b, k):
    return b[k]["value"] if k in b else None


def qid_of(uri):
    return uri.rsplit("/", 1)[-1] if uri else None


def L(b, k):
    """The label the label service bound for ``?k``, None when the item has none in NAME_LANGUAGES: the service then
    binds the item's own id, which is no name and is never stored as one."""
    label = V(b, k + "Label")
    return None if not label or label == qid_of(V(b, k)) else label


def entities(qids, props, retries=5):
    """The entity records of up to 50 items from Wikidata's API (wbgetentities), by the id each was asked under: an
    item merged into another answers under the id asked. Retried, with backoff, on a lagging or failing server."""
    query = urllib.parse.urlencode({"action": "wbgetentities", "ids": "|".join(qids), "props": props,
                                    "format": "json", "maxlag": 5})
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(API + "?" + query, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                reply = json.load(r)
            if "error" in reply:
                raise RuntimeError(reply["error"].get("code") or "error")
            return {(entity.get("redirects") or {}).get("from", key): entity for key, entity in reply["entities"].items()}
        except Exception as e:                       # noqa: BLE001
            last = e
            if attempt == retries - 1:
                break
            wait = min(45, 5 * (attempt + 1) ** 2)
            print(f"    API retry {attempt+1}/{retries} ({getattr(e,'code',None) or e}) wait {wait}s", flush=True)
            time.sleep(wait)
    raise last


def labels_of(qids, batch=50):
    """Every label of each item, by language: {qid: {language: label}}."""
    qids, held = sorted(set(qids)), {}
    for at in range(0, len(qids), batch):
        for qid, entity in entities(qids[at:at + batch], "labels").items():
            held[qid] = {language: label["value"] for language, label in (entity.get("labels") or {}).items()}
        if (at // batch) % 100 == 99:
            print(f"    labels: {at + batch}/{len(qids)} items read", flush=True)
    return held


def _latin(text):
    """Whether every letter of ``text`` is of the Latin script."""
    return all(unicodedata.name(ch, "").startswith("LATIN") for ch in text if ch.isalpha())


def _plain(label):
    """Whether a label carries no bracketed qualifier: a page title's disambiguator written into the label
    ('Volodino (Tomsk)', 'Huangcun (kapital sa baranggay sa ...)')."""
    return not any(mark in label for mark in "()（）")


def name_of(labels):
    """An item's one name among its labels {language: label}: its label in the first of NAME_LANGUAGES it has; else a
    regional English label; else the label most of its languages write, read first among the labels in Latin script
    (the script of the tables' other names) that carry no bracketed qualifier, then among all that carry none, then
    among those in Latin script, then among all. A tie goes to the first language in code order. None for an item
    no language names. The name is always a label as Wikidata writes it."""
    for language in NAME_LANGUAGES:
        if labels.get(language):
            return labels[language]
    held = [label for _language, label in sorted(labels.items()) if label]
    regional = [label for language, label in sorted(labels.items()) if label and language.startswith("en-")]
    for group in (regional, [label for label in held if _latin(label) and _plain(label)], [label for label in held if _plain(label)],
                  [label for label in held if _latin(label)], held):
        if group:
            shared = collections.Counter(group)
            return max(group, key=lambda label: (shared[label], -group.index(label)))
    return None


def parse_point(wkt):
    """'Point(lng lat)' -> (lat, lng)."""
    if not wkt or not wkt.startswith("Point("):
        return (None, None)
    try:
        lng, lat = wkt[6:-1].split()
        return (float(lat), float(lng))
    except Exception:                                 # noqa: BLE001
        return (None, None)


# Wikidata's official English label -> the colloquial form people type in a CSV / question ("in China").
# Applied to country.name AND settlement.country (denormalized) so name-based filters match.
NAME_FIX = {
    "People's Republic of China": "China",
    "United States of America": "United States",
    "Czech Republic": "Czechia",
    "Republic of the Congo": "Congo",
    "Democratic Republic of the Congo": "DR Congo",
}


def fix_name(n):
    return NAME_FIX.get(n, n) if n else n


# --- queries -----------------------------------------------------------------------------------------------
COUNTRY_Q = """SELECT ?c ?cLabel ?iso2 ?iso3 ?cont ?contLabel ?cap ?cur ?curCode ?curLabel ?pop ?area ?lang ?langLabel WHERE {
  { ?c wdt:P31 wd:Q3624078 } UNION { ?c wdt:P31 wd:Q6256 }
  FILTER NOT EXISTS { ?c wdt:P576 ?dis }
  OPTIONAL { ?c wdt:P297 ?iso2 }
  OPTIONAL { ?c wdt:P298 ?iso3 }
  OPTIONAL { ?c wdt:P30 ?cont }
  OPTIONAL { ?c wdt:P36 ?cap }
  OPTIONAL { ?c wdt:P38 ?cur . OPTIONAL { ?cur wdt:P498 ?curCode } }
  OPTIONAL { ?c wdt:P1082 ?pop }
  OPTIONAL { ?c wdt:P2046 ?area }
  OPTIONAL { ?c wdt:P37 ?lang }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "__LANGUAGES__". }
}"""

CURRENCY_Q = """SELECT ?cur ?curLabel ?code ?symbol WHERE {
  ?country wdt:P31 wd:Q3624078 ; wdt:P38 ?cur .
  OPTIONAL { ?cur wdt:P498 ?code }
  OPTIONAL { ?cur wdt:P5061 ?symbol }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "__LANGUAGES__". }
}"""

ELEMENT_Q = """SELECT ?e ?eLabel ?sym ?num ?mass WHERE {
  ?e wdt:P31 wd:Q11344 .
  OPTIONAL { ?e wdt:P246 ?sym }
  OPTIONAL { ?e wdt:P1086 ?num }
  OPTIONAL { ?e wdt:P2067 ?mass }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "__LANGUAGES__". }
}"""

SETTLE_TMPL = """SELECT ?s ?sLabel ?pop ?coord ?country ?countryLabel ?admin ?adminLabel WHERE {
  ?s wdt:P31/wdt:P279* wd:Q486972 ;
     wdt:P1082 ?pop ;
     wdt:P17 ?country .
  FILTER(?pop >= __LO__ && ?pop < __HI__)
  OPTIONAL { ?s wdt:P625 ?coord }
  OPTIONAL { ?s wdt:P131 ?admin }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "__LANGUAGES__". }
}"""

# Per-COUNTRY variant: binding P17 to one country lets WDQS use the country index, so the query is bounded
# and fast even at low populations (the global P279* path times out below ~50k). Used for the long tail.
SETTLE_C_TMPL = """SELECT ?s ?sLabel ?pop ?coord ?admin ?adminLabel WHERE {
  ?s wdt:P31/wdt:P279* wd:Q486972 ;
     wdt:P17 wd:__CQ__ ;
     wdt:P1082 ?pop .
  FILTER(?pop >= __LO__ && ?pop < __HI__)
  OPTIONAL { ?s wdt:P625 ?coord }
  OPTIONAL { ?s wdt:P131 ?admin }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "__LANGUAGES__". }
}"""


def _query(template):
    """A query template with the label service's languages placed: NAME_LANGUAGES, in order."""
    return template.replace("__LANGUAGES__", ",".join(NAME_LANGUAGES))


# --- fetch + normalize (uniform dict keys: upsert reads columns from rows[0]) -------------------------------
def fetch_countries():
    by = {}
    for b in wdqs(_query(COUNTRY_Q), retries=5):
        cq = qid_of(V(b, "c"))
        if not cq:
            continue
        r = by.setdefault(cq, {"qid": cq, "name": None, "iso2": None, "iso3": None, "continent_qid": None,
                               "continent": None, "capital_qid": None, "currency_code": None,
                               "currency_name": None, "population": None, "area_km2": None,
                               "official_language": None, "_cont": None})
        def setn(k, val):
            if val is not None and not r.get(k):
                r[k] = val
        setn("name", L(b, "c"))
        setn("iso2", V(b, "iso2")); setn("iso3", V(b, "iso3"))
        setn("continent_qid", qid_of(V(b, "cont"))); setn("_cont", L(b, "cont"))
        setn("capital_qid", qid_of(V(b, "cap")))
        setn("currency_code", V(b, "curCode") or qid_of(V(b, "cur")))
        setn("currency_name", L(b, "cur"))
        setn("official_language", L(b, "lang"))
        if V(b, "pop") and not r["population"]:
            try: r["population"] = int(float(V(b, "pop")))
            except Exception: pass                                          # noqa: BLE001
        if V(b, "area") and not r["area_km2"]:
            try: r["area_km2"] = float(V(b, "area"))
            except Exception: pass                                          # noqa: BLE001
    out = []
    for r in by.values():
        if not r["name"]:                                                   # skip label-less stubs
            continue
        r["continent"] = _CONTINENT.get(r.get("iso2")) or r.pop("_cont", None)
        r.pop("_cont", None)
        r["name"] = fix_name(r["name"])
        out.append(r)
    return out


def fetch_currencies():
    by = {}
    for b in wdqs(_query(CURRENCY_Q), retries=5):
        cq = qid_of(V(b, "cur"))
        code = V(b, "code") or cq
        if not code or not L(b, "cur"):
            continue
        by.setdefault(code, {"code": code, "qid": cq, "name": L(b, "cur"), "symbol": V(b, "symbol")})
    return list(by.values())


def fetch_elements():
    by = {}
    for b in wdqs(_query(ELEMENT_Q), retries=5):
        sym = V(b, "sym")
        if not sym or not L(b, "e"):
            continue
        r = by.setdefault(sym, {"symbol": sym, "qid": qid_of(V(b, "e")), "name": L(b, "e"),
                                "atomic_number": None, "mass": None})
        if V(b, "num") and r["atomic_number"] is None:
            try: r["atomic_number"] = int(float(V(b, "num")))
            except Exception: pass                                          # noqa: BLE001
        if V(b, "mass") and r["mass"] is None:
            try: r["mass"] = float(V(b, "mass"))
            except Exception: pass                                          # noqa: BLE001
    return list(by.values())


def settlements_from(bindings, capitals, cq=None, cname=None):
    """One row a settlement from a band's bindings. A settlement, or its administrative entity, the label service
    names in none of NAME_LANGUAGES has no name here: ``name_rows`` names it."""
    by = {}
    for b in bindings:
        sq = qid_of(V(b, "s"))
        if not sq:
            continue
        if sq not in by:
            lat, lng = parse_point(V(b, "coord")); pop = V(b, "pop")
            by[sq] = {"qid": sq, "name": L(b, "s"),
                      "country_qid": (cq or qid_of(V(b, "country"))),
                      "country": (cname or fix_name(L(b, "country"))), "admin_qid": qid_of(V(b, "admin")),
                      "admin": L(b, "admin"),
                      "population": (int(float(pop)) if pop else None), "lat": lat, "lng": lng,
                      "timezone": None, "is_capital": (sq in capitals)}
        else:
            r = by[sq]
            if r["lat"] is None:
                r["lat"], r["lng"] = parse_point(V(b, "coord"))
            if not r["admin_qid"] and V(b, "admin"):
                r["admin_qid"] = qid_of(V(b, "admin")); r["admin"] = L(b, "admin")
    return list(by.values())


def name_rows(rows):
    """The settlement rows, each one that has no name, and each administrative entity that has none, named by
    ``name_of`` over all its labels. A settlement no language names is no row: nothing could match it."""
    need = {r["qid"] for r in rows if not r["name"]} | {r["admin_qid"] for r in rows if r["admin_qid"] and not r["admin"]}
    if not need:
        return rows
    names = {qid: name_of(labels) for qid, labels in labels_of(need).items()}
    for r in rows:
        r["name"] = r["name"] or names.get(r["qid"])
        r["admin"] = r["admin"] or names.get(r["admin_qid"])
    return [r for r in rows if r["name"]]


def fetch_band(lo, hi, depth=0):
    """One population band; if too heavy for WDQS, bisect by population and recurse."""
    try:
        return wdqs(_query(SETTLE_TMPL).replace("__LO__", str(lo)).replace("__HI__", str(hi)), timeout=55, retries=2)
    except Exception as e:                                                  # noqa: BLE001
        if hi - lo <= 1 or depth >= 30:
            print(f"    [{lo},{hi}) FAILED (depth {depth}): {e}", flush=True)
            return []
        mid = (lo + hi) // 2
        print(f"    [{lo},{hi}) heavy -> bisect at {mid}", flush=True)
        return fetch_band(lo, mid, depth + 1) + fetch_band(mid, hi, depth + 1)


def fetch_country_band(cq, lo, hi, depth=0):
    """Settlements of ONE country in a population band (country-indexed -> fast); bisect on timeout."""
    try:
        q = _query(SETTLE_C_TMPL).replace("__CQ__", cq).replace("__LO__", str(lo)).replace("__HI__", str(hi))
        return wdqs(q, timeout=55, retries=2)
    except Exception as e:                                                  # noqa: BLE001
        if hi - lo <= 1 or depth >= 26:
            print(f"      {cq} [{lo},{hi}) FAILED: {e}", flush=True)
            return []
        mid = (lo + hi) // 2
        return fetch_country_band(cq, lo, mid, depth + 1) + fetch_country_band(cq, mid, hi, depth + 1)


REGION_Q = """SELECT ?a ?r WHERE {
  VALUES ?a { __ADMINS__ }
  VALUES ?r { __REGIONS__ }
  ?a wdt:P131* ?r .
}"""


def sync_regions(batch=200):
    """Each settlement's region: the row of ``admin`` (the first-level country subdivisions, the knowledgebase's
    state table) that its administrative entity (``admin_qid``, P131) is, or lies in upward along P131. An entity
    lying in two takes the lowest qid. Writes settlement.region_qid, which build_qid_world.py projects into
    knowledgebase."city" as the city's located-in entity: the entity of the knowledgebase it lies in.

    Serving reads settlement ("near Paris"): an ALTER, even ADD COLUMN IF NOT EXISTS, takes the table's exclusive
    lock until its transaction ends, and a transaction held open across the Wikidata reads blocked every such read
    for 35 minutes (2026-12-01). The column is added only when missing, in its own short transaction, and no
    connection is held across the reads: the server dropped one left idle through them, and the fill's 45 minutes
    of reads were lost at its write. The write opens its own."""
    from psycopg2.extras import execute_values
    cn = connect()
    try:
        cur = cn.cursor()
        cur.execute("SELECT 1 FROM pg_attribute WHERE attrelid = 'settlement'::regclass "
                    "AND attname = 'region_qid' AND NOT attisdropped")
        if cur.fetchone() is None:
            cur.execute("SET LOCAL lock_timeout = '10s'")
            cur.execute("ALTER TABLE settlement ADD COLUMN region_qid text")
        cn.commit()
        cur.execute("SELECT qid FROM admin WHERE qid IS NOT NULL")
        regions = sorted({row[0] for row in cur.fetchall()})
        cur.execute("SELECT DISTINCT admin_qid FROM settlement WHERE admin_qid IS NOT NULL")
        admins = sorted({row[0] for row in cur.fetchall()})
        cn.commit()
    finally:
        cn.close()
    found = {admin: {admin} for admin in admins if admin in set(regions)}
    rest = [admin for admin in admins if admin not in found]
    values = " ".join("wd:" + qid for qid in regions)
    for at in range(0, len(rest), batch):
        part = rest[at:at + batch]
        query = REGION_Q.replace("__ADMINS__", " ".join("wd:" + qid for qid in part)).replace("__REGIONS__", values)
        for b in wdqs(query):
            admin, region = qid_of(V(b, "a")), qid_of(V(b, "r"))
            if admin and region:
                found.setdefault(admin, set()).add(region)
        print(f"  regions: {min(at + batch, len(rest))}/{len(rest)} administrative entities read, {len(found)} placed", flush=True)
        time.sleep(1)
    pairs = [(admin, min(held, key=lambda qid: (len(qid), qid))) for admin, held in sorted(found.items())]
    cn = connect()
    try:
        cur = cn.cursor()
        cur.execute("UPDATE settlement SET region_qid = NULL WHERE region_qid IS NOT NULL")
        execute_values(cur, "UPDATE settlement s SET region_qid = v.region FROM (VALUES %s) v(admin, region) "
                            "WHERE s.admin_qid = v.admin", pairs, page_size=1000)
        cn.commit()
        cur.execute("SELECT count(*), count(region_qid) FROM settlement")
        total, placed = cur.fetchone()
    finally:
        cn.close()
    print(f"regions: {placed} of {total} settlements placed in a region ({len(pairs)} of {len(admins)} admin entities)", flush=True)
    return placed, total


def name_stored(apply=False, out=None, batch=2000):
    """Name the stored settlements, and their administrative entities, that carry their own id as their name: rows
    written while this sync read English labels alone and stored the id the label service binds for an item without
    one (through 2026-12-03; 25,676 of 200,886 settlements, Bradford among them). Each takes ``name_of`` over all its
    labels; a settlement no language names is removed. A settlement's stored country name follows its country's row,
    and entity_label follows the settlements. Without ``apply`` nothing is written; ``out`` takes the names as JSON.

    No connection is held across the Wikidata reads, and the writes go in batches, each its own transaction, so no
    served read of settlement waits on them. Returns (settlements named, removed, administrative entities named)."""
    from psycopg2.extras import execute_values
    cn = connect()
    try:
        cur = cn.cursor()
        cur.execute("SELECT qid FROM settlement WHERE name = qid")
        unnamed = sorted(row[0] for row in cur.fetchall())
        cur.execute("SELECT DISTINCT admin_qid FROM settlement WHERE admin = admin_qid")
        admins = sorted(row[0] for row in cur.fetchall())
        cur.execute("SELECT count(*) FROM settlement s JOIN country c ON c.qid = s.country_qid WHERE s.country IS DISTINCT FROM c.name")
        strayed = cur.fetchone()[0]
        cn.commit()
    finally:
        cn.close()
    print(f"settlements named by their id: {len(unnamed)}; administrative entities: {len(admins)}; "
          f"settlements whose country name is not their country's: {strayed}", flush=True)
    labels = labels_of(set(unnamed) | set(admins))
    names = {qid: name_of(labels.get(qid, {})) for qid in set(unnamed) | set(admins)}
    named = [(qid, names[qid]) for qid in unnamed if names[qid]]
    removed = [qid for qid in unnamed if not names[qid]]
    places = [(qid, names[qid]) for qid in admins if names[qid]]
    took = collections.Counter(next((language for language in NAME_LANGUAGES if labels[qid].get(language) == name),
                                    "another language, Latin script" if _latin(name) else "another language, another script")
                               for qid, name in named)
    print(f"  settlements: {len(named)} named ({dict(took)}), {len(removed)} no language names", flush=True)
    print(f"  administrative entities: {len(places)} named, {len(admins) - len(places)} no language names", flush=True)
    if out:
        with open(out, "w", encoding="utf-8", newline=chr(10)) as handle:
            json.dump({"settlements": dict(named), "removed": removed, "administrative entities": dict(places),
                       "labels": {qid: labels.get(qid, {}) for qid in unnamed if not labels.get(qid, {}).get("en")}},
                      handle, ensure_ascii=False, indent=0, sort_keys=True)
    if not apply:
        print("  nothing written (--apply writes)", flush=True)
        return len(named), len(removed), len(places)
    cn = connect()
    try:
        cur = cn.cursor()
        for at in range(0, len(named), batch):
            execute_values(cur, "UPDATE settlement s SET name = v.name FROM (VALUES %s) v(qid, name) "
                                "WHERE s.qid = v.qid AND s.name = s.qid", named[at:at + batch], page_size=batch)
            cn.commit()
        for at in range(0, len(removed), batch):
            cur.execute("DELETE FROM settlement WHERE qid = ANY(%s) AND name = qid", (removed[at:at + batch],))
            cn.commit()
        for at in range(0, len(places), batch):
            execute_values(cur, "UPDATE settlement s SET admin = v.name FROM (VALUES %s) v(qid, name) "
                                "WHERE s.admin_qid = v.qid AND s.admin = s.admin_qid", places[at:at + batch], page_size=batch)
            cn.commit()
        cur.execute("UPDATE settlement s SET admin = NULL WHERE s.admin = s.admin_qid")
        cur.execute("UPDATE settlement s SET country = c.name FROM country c "
                    "WHERE c.qid = s.country_qid AND s.country IS DISTINCT FROM c.name")
        cn.commit()
        cur.execute("DELETE FROM entity_label e WHERE e.kind = 'settlement' "
                    "AND NOT EXISTS (SELECT 1 FROM settlement s WHERE s.qid = e.qid)")
        cur.execute("UPDATE entity_label e SET label = s.name FROM settlement s "
                    "WHERE e.kind = 'settlement' AND NOT e.is_alias AND e.qid = s.qid AND e.label IS DISTINCT FROM s.name")
        cn.commit()
        cur.execute("SELECT count(*), count(*) FILTER (WHERE name = qid), count(*) FILTER (WHERE admin = admin_qid) FROM settlement")
        total, left, left_admins = cur.fetchone()
    finally:
        cn.close()
    print(f"  written: {total} settlements, {left} still named by their id, {left_admins} by their entity's", flush=True)
    return len(named), len(removed), len(places)


LABELS_SQL = """INSERT INTO entity_label(qid,label,lang,is_alias,kind)
SELECT qid,name,'en',false,'settlement' FROM settlement WHERE name IS NOT NULL
UNION ALL SELECT qid,name,'en',false,'country' FROM country WHERE name IS NOT NULL
UNION ALL SELECT qid,name,'en',false,'continent' FROM continent
UNION ALL SELECT COALESCE(qid,code),name,'en',false,'currency' FROM currency WHERE name IS NOT NULL
UNION ALL SELECT COALESCE(qid,symbol),name,'en',false,'element' FROM element WHERE name IS NOT NULL"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true", help="TRUNCATE world tables first (clean build)")
    ap.add_argument("--min-pop", type=int, default=1000, help="lowest settlement population to import")
    ap.add_argument("--high-only", action="store_true", help="only pop>=100000 (fast seed)")
    ap.add_argument("--regions", action="store_true", help="only place each settlement in its region (sync_regions)")
    ap.add_argument("--names", action="store_true", help="only name the stored settlements that carry their id as name")
    ap.add_argument("--apply", action="store_true", help="with --names: write (without it, a report only)")
    ap.add_argument("--out", help="with --names: a JSON file that takes the names")
    a = ap.parse_args()
    min_pop = 100000 if a.high_only else a.min_pop

    if a.regions:                                    # the staging tables exist: their regions only, no schema applied
        sync_regions()
        return
    if a.names:
        name_stored(apply=a.apply, out=a.out)
        return
    cn = connect(); cur = cn.cursor()
    ensure_schema(cn)
    if a.reset:
        cur.execute("TRUNCATE settlement,country,admin,continent,currency,element,timezone,entity_label")
        cn.commit(); print("reset: truncated world tables", flush=True)

    conts = {"Q15": "Africa", "Q48": "Asia", "Q46": "Europe", "Q49": "North America",
             "Q18": "South America", "Q538": "Oceania", "Q51": "Antarctica"}
    upsert(cn, "continent", [{"qid": q, "name": n} for q, n in conts.items()]); cn.commit()

    print("countries...", flush=True)
    crows = fetch_countries(); upsert(cn, "country", crows); cn.commit()
    capitals = {r["capital_qid"] for r in crows if r.get("capital_qid")}
    print(f"  countries {len(crows)} ({sum(1 for r in crows if r.get('continent'))} with continent)", flush=True)

    print("currencies...", flush=True)
    cu = fetch_currencies(); upsert(cn, "currency", cu); cn.commit(); print(f"  currencies {len(cu)}", flush=True)
    print("elements...", flush=True)
    el = fetch_elements(); upsert(cn, "element", el); cn.commit(); print(f"  elements {len(el)}", flush=True)

    # Big cities (pop>=50000): GLOBAL bands — small result sets, fast, and catches cities in dependent
    # territories not in the sovereign-country list. Below 50k the global P279* path times out, so the
    # long tail is pulled per-country (the P17 index makes each query bounded + fast).
    HI_FLOOR = 50000
    total = 0
    print("settlements (global, pop>=50000)...", flush=True)
    for lo, hi in [(100000, 10 ** 9), (50000, 100000)]:
        if hi <= min_pop:
            continue
        lo = max(lo, min_pop)
        srows = name_rows(settlements_from(fetch_band(lo, hi), capitals))
        upsert(cn, "settlement", srows); cn.commit(); total += len(srows)
        print(f"  band [{lo},{hi}): +{len(srows)}  (total {total})", flush=True)
        time.sleep(1)
    if min_pop < HI_FLOOR:
        print(f"settlements (per-country, pop {min_pop}-{HI_FLOOR})...", flush=True)
        for i, r in enumerate(crows):
            cq, cname = r["qid"], r["name"]
            srows = name_rows(settlements_from(fetch_country_band(cq, min_pop, HI_FLOOR), capitals, cq, cname))
            if srows:
                upsert(cn, "settlement", srows); cn.commit(); total += len(srows)
                print(f"  [{i+1}/{len(crows)}] {cname}: +{len(srows)}  (total {total})", flush=True)

    print("regions...", flush=True)
    cn.close()                                       # idle through the region reads, a held connection is dropped
    sync_regions()
    cn = connect(); cur = cn.cursor()
    print("entity_label...", flush=True)
    cur.execute(LABELS_SQL); cn.commit()
    cur.execute("SELECT count(*) FROM settlement"); ns = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM country"); nc = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM entity_label"); nl = cur.fetchone()[0]
    print(f"DONE: {ns} settlements / {nc} countries / {nl} labels", flush=True)
    cn.close()


if __name__ == "__main__":
    main()
