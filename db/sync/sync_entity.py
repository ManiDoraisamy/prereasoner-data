"""Faithful per-TYPE Wikidata sync plus an explicit single-entity maintenance command.
This module is an offline sync tool; it is never imported by the serving request path.

For a taxonomy type (qid), this:
  1. DISCOVERS the type's real schema from Wikidata (property-frequency over a sample of
     its instances), keeping real-ATTRIBUTE properties (WikibaseItem / Quantity / Time /
     String / Monolingualtext / GlobeCoordinate) and dropping Wikimedia cruft.
  2. CREATES the faithful table with one TEXT column per kept property (snake_cased
     label) + qid + name; item-valued properties store the related entity's QID (FK).
  3. POPULATES it from WDQS — bulk (--max N), schema-only (--schema-only), or an explicit
     operator-selected entity (--lazy VALUE).

The per-entity mode is an operator maintenance action: knowledgebase."<exact Wikidata label>"
tables start EMPTY (or nonexistent — ensure_table creates them for this maintenance run).
Each explicitly synchronized entity is also registered in knowledgebase."words" so it resolves
in the next offline snapshot. This module is never called by serving.

Run:
  export KB_PG_HOST=... KB_PG_PASSWORD=...        # see db/sync/_conn.py
  python db/sync/sync_entity.py --qid Q6256 --label country --max 1000   # bulk one type
  python db/sync/sync_entity.py --qid Q515  --label city --schema-only   # table only, no rows
  python db/sync/sync_entity.py --qid Q515  --label city --lazy "Kyoto"  # sync one entity offline
  python db/sync/sync_entity.py --label "political party" --words     # register the words its rows lack
  python db/sync/sync_entity.py --label politician --verify [--apply]  # check the rows against Wikidata and fix them
"""
from __future__ import annotations
import argparse
import json
import re
import sys
import unicodedata
import urllib.parse
import urllib.request

try:
    from _conn import connect
    from _embed import Embedder, pgvector_literal, normalize_surface
    from sync_wikidata import wdqs, qid_of, V, ENDPOINT, UA, NAME_LANGUAGES
except ImportError:
    from ._conn import connect
    from ._embed import Embedder, pgvector_literal, normalize_surface
    from .sync_wikidata import wdqs, qid_of, V, ENDPOINT, UA, NAME_LANGUAGES


def _pg():
    return connect()


def wbsearch(value, limit=7):
    """Wikidata search API (INDEXED, fast) — label/altLabel candidates for a CSV cell value."""
    url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "wbsearchentities", "search": value, "language": "en", "format": "json", "limit": limit, "type": "item"})
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=20) as r:
        return [s["id"] for s in json.load(r).get("search", [])]


def ask(q):
    """A SPARQL ASK -> bool (cheap type check, no full scan)."""
    data = urllib.parse.urlencode({"query": q, "format": "json"}).encode()
    req = urllib.request.Request(ENDPOINT, data=data, headers={
        "User-Agent": UA, "Accept": "application/sparql-results+json", "Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r).get("boolean", False)

LABEL_LANGUAGES = "(" + ", ".join(json.dumps(language) for language in NAME_LANGUAGES) + ")"   # a SPARQL IN list
KEEP_TYPES = {"WikibaseItem", "Quantity", "Time", "String", "Monolingualtext", "GlobeCoordinate"}
DROP_LABEL = re.compile(r"\b(image|category|id|logo|banner|icon|audio|gallery|template|wikimedia)\b", re.I)


def snake(label):
    s = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    return s or "prop"


def discover(qid, topk=16):
    """Return [(pid, col_name, label, wd_type)] — the type's real-ATTRIBUTE Wikidata properties,
    schema-FROM-Wikidata. Two cheap queries: (1) property frequency over a SAMPLE of instances,
    no labels; (2) labels for just the ~50 candidate properties."""
    ids = [qid_of(V(b, "x")) for b in wdqs(f"SELECT ?x WHERE {{ ?x wdt:P31 wd:{qid} }} LIMIT 40", timeout=30, retries=3)]
    ids = [i for i in ids if i]
    if not ids:
        return []
    xvals = " ".join(f"wd:{i}" for i in ids)                              # explicit instances -> WDQS stays bounded
    q1 = (f"SELECT ?prop ?t (COUNT(DISTINCT ?x) AS ?n) WHERE {{ VALUES ?x {{ {xvals} }} ?x ?dc ?v . "
          f"?prop wikibase:directClaim ?dc ; wikibase:propertyType ?t . }} GROUP BY ?prop ?t ORDER BY DESC(?n) LIMIT 50")
    cand = []
    for b in wdqs(q1, timeout=45, retries=3):
        pid = qid_of(V(b, "prop")); wt = (V(b, "t") or "").rsplit("#", 1)[-1]
        if pid != "P31" and wt in KEEP_TYPES:
            cand.append((pid, wt))
    if not cand:
        return []
    vals = " ".join(f"wd:{p}" for p, _ in cand)
    q2 = (f"SELECT ?prop ?propLabel WHERE {{ VALUES ?prop {{ {vals} }} "
          f"SERVICE wikibase:label {{ bd:serviceParam wikibase:language '{','.join(NAME_LANGUAGES)}'. }} }}")
    lbls = {qid_of(V(b, "prop")): (b.get("propLabel", {}) or {}).get("value", "") for b in wdqs(q2, timeout=30)}
    out, seen = [], {"qid", "name"}                          # reserve the key columns (a prop labeled "name"
    #                                                          otherwise collides -> CREATE TABLE DuplicateColumn)
    for pid, wt in cand:
        lbl = lbls.get(pid)
        if not lbl or lbl == pid:                            # no label in NAME_LANGUAGES: the service binds the id,
            continue                                         # which names no column
        if DROP_LABEL.search(lbl):
            continue
        col = snake(lbl)
        if col in seen:
            continue
        seen.add(col); out.append((pid, col, lbl, wt))
        if len(out) >= topk:
            break
    return out


def fetch(qid, props, limit):
    """Instances of qid + each kept property, ONE ROW PER ENTITY via GROUP BY ?x + SAMPLE — multi-valued
    props (a country has several official languages) otherwise cross-product and LIMIT eats it."""
    sel = ["?x", "(SAMPLE(?nm) AS ?name)"]
    where = [f"OPTIONAL {{ ?x rdfs:label ?nm . FILTER(lang(?nm) IN {LABEL_LANGUAGES}) }}"]
    for i, (pid, col, _lbl, wt) in enumerate(props):                          # item-valued props keep the ENTITY IRI
        v = f"v{i}"                                                           # -> the related entity's qid below:
        where.append(f"OPTIONAL {{ ?x wdt:{pid} ?{v} }}")                    # a qid FK, NOT a label
        sel.append(f"(SAMPLE(?{v}) AS ?{col})")
    q = (f"SELECT {' '.join(sel)} WHERE {{ ?x wdt:P31 wd:{qid} . FILTER NOT EXISTS {{ ?x wdt:P576 ?d }} "
         f"{' '.join(where)} }} GROUP BY ?x LIMIT {limit}")
    rows = []
    for b in wdqs(q, timeout=58, retries=4):
        xq = qid_of(V(b, "x"))
        if not xq or not V(b, "name") or V(b, "name") == xq:
            continue
        r = {"qid": xq, "name": V(b, "name")}
        for _pid, col, _lbl, wt in props:
            val = V(b, col)
            if val is not None:
                r[col] = qid_of(val) if wt == "WikibaseItem" else val        # FK column -> related entity's qid
        rows.append(r)
    return rows


def find_entity(value, type_qid):
    """Find a Wikidata entity named `value` under type_qid for an explicit sync action."""
    for cq in wbsearch(value):
        try:
            if ask(f"ASK {{ wd:{cq} wdt:P31/wdt:P279* wd:{type_qid} }}"):
                return cq
        except Exception:                                          # noqa: BLE001 — one bad candidate shouldn't abort
            continue
    return None


def fetch_one(eqid, props):
    """Property values for ONE entity (the faithful row); item-valued props keep the related entity's qid (FK)."""
    sel, where = ["(SAMPLE(?nm) AS ?name)"], [f"BIND(wd:{eqid} AS ?x)",
                                               f"OPTIONAL {{ ?x rdfs:label ?nm . FILTER(lang(?nm) IN {LABEL_LANGUAGES}) }}"]
    for i, (pid, col, _l, wt) in enumerate(props):
        v = f"v{i}"
        where.append(f"OPTIONAL {{ ?x wdt:{pid} ?{v} }}")                    # item-valued -> the entity IRI (qid below)
        sel.append(f"(SAMPLE(?{v}) AS ?{col})")
    bs = wdqs(f"SELECT {' '.join(sel)} WHERE {{ {' '.join(where)} }}", timeout=30, retries=2)
    if not bs:
        return None
    b = bs[0]; r = {"qid": eqid, "name": V(b, "name")}
    for _pid, col, _l, wt in props:
        val = V(b, col)
        if val is not None:
            r[col] = qid_of(val) if wt == "WikibaseItem" else val            # FK column -> related entity's qid
    return r


def wlabel(cur, type_qid):
    """the EXACT Wikidata label = the wikipedia table name for a type qid (knowledgebase."types".label)."""
    cur.execute('SELECT label FROM knowledgebase."types" WHERE qid=%s', (type_qid,))
    r = cur.fetchone()
    return (str(r[0]) if r and r[0] else type_qid)[:63]


def ensure_table(cur, label, props):
    """Create the faithful exact-label table for an offline maintenance action."""
    coldefs = ['"qid" TEXT PRIMARY KEY', '"name" TEXT'] + [f'"{c}" TEXT' for _p, c, _l, _t in props]
    cur.execute(f'CREATE TABLE IF NOT EXISTS knowledgebase."{label}" ({", ".join(coldefs)})')


_PROPS_CACHE = {}                                                            # type_qid -> discovered props


def ensure_entity(eqid, type_qid, value=None):
    """Synchronize one explicitly selected entity and register its lookup word.

    This function is for the offline maintenance command only; serving never calls it.
    """
    conn = _pg(); conn.autocommit = True; cur = conn.cursor()
    wl = wlabel(cur, type_qid)
    props = _PROPS_CACHE.get(type_qid)
    if props is None:
        props = _PROPS_CACHE[type_qid] = discover(type_qid)
    ensure_table(cur, wl, props)
    cur.execute(f'SELECT 1 FROM knowledgebase."{wl}" WHERE qid=%s', (eqid,))
    if cur.fetchone():
        return eqid                                                          # already synced
    row = fetch_one(eqid, props) or {"qid": eqid}
    row["name"] = row.get("name") or value                                   # a fetch with no label: the cell
    if not row["name"]:                                                      # an id is no name: no row, no word
        raise ValueError(f"{eqid} has no label in {NAME_LANGUAGES} and no cell names it")
    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='knowledgebase' AND table_name=%s", (wl,))
    existing = {r[0] for r in cur.fetchall()}                                # insert only into columns that exist
    cols = [c for c in (["qid", "name"] + [c for _p, c, _l, _t in props]) if c in existing]
    cur.execute(f'INSERT INTO knowledgebase."{wl}" ({", ".join(chr(34)+c+chr(34) for c in cols)}) '
                f'VALUES ({", ".join(["%s"]*len(cols))}) ON CONFLICT (qid) DO NOTHING',
                [str(row.get(c)) if row.get(c) is not None else None for c in cols])
    nm = row["name"]
    surface = value or nm                                                    # the word's key and vector are its own:
    vec = Embedder.get().encode([surface])[0]                                # those of the name found no cell written otherwise
    cur.execute('INSERT INTO knowledgebase."words"(surface,canonical,type,norm,embedding,qid) '
                'SELECT %s,%s,%s,%s,%s::vector,%s WHERE NOT EXISTS (SELECT 1 FROM knowledgebase."words" '
                'WHERE type = %s AND qid = %s AND surface = %s)',
                (surface, nm, wl, normalize_surface(surface), pgvector_literal(vec), eqid, wl, eqid, surface))
    print(f'  lazy: synced {nm!r} ({eqid}) -> knowledgebase."{wl}"', flush=True)
    return eqid


def register_words(cur, label, batch=2000):
    """Register in knowledgebase."words" every row of knowledgebase."<label>" that has no word of that type: its name
    as surface and canonical, its stored key (normalize_surface), its bge-small vector and its qid. A row without a
    word is never matched: no cell reaches it, by name or by meaning (training/kb_tables/vectors.py encodes the words).
    Returns the number registered."""
    from psycopg2.extras import execute_values
    cur.execute(f'SELECT p.qid, p.name FROM knowledgebase."{label}" p '                       # nosec B608: a table name
                'WHERE p.qid IS NOT NULL AND p.name IS NOT NULL AND p.name <> p.qid AND NOT EXISTS '
                '(SELECT 1 FROM knowledgebase."words" w WHERE w.qid = p.qid AND w.type = %s) ORDER BY p.qid', (label,))
    missing = [(qid, name.strip()) for qid, name in cur.fetchall() if name and name.strip()]
    embedder = Embedder.get()
    for at in range(0, len(missing), batch):
        part = missing[at:at + batch]
        vectors = embedder.encode([name for _qid, name in part])
        execute_values(cur, 'INSERT INTO knowledgebase."words"(surface,canonical,type,norm,embedding,qid) VALUES %s',
                       [(name, name, label, normalize_surface(name), pgvector_literal(vector), qid)
                        for (qid, name), vector in zip(part, vectors)], template="(%s,%s,%s,%s,%s::vector,%s)")
    print(f'  words: {len(missing)} rows of knowledgebase."{label}" registered', flush=True)
    return len(missing)


def lazy_resolve(value, type_qid, label=None):
    """Explicitly resolve and synchronize one operator-selected entity."""
    eqid = find_entity(value, type_qid)
    if not eqid:
        print(f"  lazy: {value!r} not found in Wikidata as {type_qid}", flush=True); return None
    return ensure_entity(eqid, type_qid, value)


HUMAN = "Q5"
OCCUPATION = "Q12737077"                                                     # a type under it is held by people (P106)
WALK_STEPS = 12                                                              # subclass steps walked up from a class


def _fold(text):
    """A name as names are compared: case folded, accents dropped, spaces single."""
    return " ".join("".join(ch for ch in unicodedata.normalize("NFKD", str(text).casefold())
                            if not unicodedata.combining(ch)).split())


def _items(qids):
    """{item: {"classes", "jobs", "links", "names", "label"}}: its classes (P31), occupations (P106), sitelinks, every
    label and alias it has in any language (folded), and its English label."""
    out = {q: {"classes": set(), "jobs": set(), "links": 0, "names": set(), "label": None} for q in qids}
    for at in range(0, len(qids), 60):
        part = " ".join("wd:" + q for q in qids[at:at + 60])
        for b in wdqs(f"SELECT ?x ?c WHERE {{ VALUES ?x {{ {part} }} ?x wdt:P31 ?c }}", timeout=60):
            out[qid_of(V(b, "x"))]["classes"].add(qid_of(V(b, "c")))
        for b in wdqs(f"SELECT ?x ?o WHERE {{ VALUES ?x {{ {part} }} ?x wdt:P106 ?o }}", timeout=60):
            out[qid_of(V(b, "x"))]["jobs"].add(qid_of(V(b, "o")))
        for b in wdqs(f"SELECT ?x ?n WHERE {{ VALUES ?x {{ {part} }} ?x wikibase:sitelinks ?n }}", timeout=60):
            out[qid_of(V(b, "x"))]["links"] = int(V(b, "n") or 0)
        for b in wdqs(f"SELECT ?x ?l WHERE {{ VALUES ?x {{ {part} }} {{ ?x rdfs:label ?l }} UNION {{ ?x skos:altLabel ?l }} }}",
                      timeout=90):
            out[qid_of(V(b, "x"))]["names"].add(_fold(V(b, "l")))
        for b in wdqs(f"SELECT ?x ?l (LANG(?l) AS ?g) WHERE {{ VALUES ?x {{ {part} }} ?x rdfs:label ?l "
                      f"FILTER(LANG(?l) IN {LABEL_LANGUAGES}) }}", timeout=60):
            held = out[qid_of(V(b, "x"))]
            if held["label"] is None or V(b, "g") == NAME_LANGUAGES[0]:      # English where it has one, else mul
                held["label"] = V(b, "l")
    return out


def _bearers(names):
    """{name: {item, ...}} of the items whose English or mul label is one of ``names``, as written (labels keep their
    case)."""
    out = {}
    names = sorted({n.strip() for n in names if n and n.strip() and len(n) <= 120})
    for at in range(0, len(names), 80):
        values = " ".join(json.dumps(n, ensure_ascii=False) + "@" + language for n in names[at:at + 80] for language in NAME_LANGUAGES)
        for b in wdqs(f"SELECT ?l ?x WHERE {{ VALUES ?l {{ {values} }} ?x rdfs:label ?l }}", timeout=60):
            out.setdefault(V(b, "l"), set()).add(qid_of(V(b, "x")))
    return out


def _ancestors(starts):
    """{class: every class it lies under, itself included}, walking subclass of (P279) WALK_STEPS steps up."""
    parents, frontier = {}, set(starts)
    for _step in range(WALK_STEPS):
        missing = sorted(c for c in frontier if c not in parents)
        for at in range(0, len(missing), 150):
            part = missing[at:at + 150]
            found = {c: set() for c in part}
            for b in wdqs(f"SELECT ?c ?p WHERE {{ VALUES ?c {{ {' '.join('wd:' + c for c in part)} }} ?c wdt:P279 ?p }}",
                          timeout=60):
                found[qid_of(V(b, "c"))].add(qid_of(V(b, "p")))
            parents.update(found)
        frontier = {p for c in frontier for p in parents.get(c, ())} - set(parents)
        if not frontier:
            break
    out = {}
    for start in starts:
        seen, todo = {start}, [start]
        while todo:
            for p in parents.get(todo.pop(), ()):
                if p not in seen:
                    seen.add(p)
                    todo.append(p)
        out[start] = seen
    return out


def decide(label, rows, written, facts, bearers, reach, tables, held_jobs):
    """verify's decisions, from what it read: ``rows`` {item: name}, ``written`` {item: the cells that reached it},
    ``facts`` (``_items``) of every row and every bearer, ``bearers`` (``_bearers``) of every cell, ``reach``
    (``_ancestors``) of every class and occupation, ``tables`` {table: its type's item}, ``held_jobs`` the occupation
    tables. (plan {"keep", "replace", "move", "remove"}, the rows kept, {kept row with no name: its label})."""
    people = {t: tables[t] for t in held_jobs} | ({"human": HUMAN} if "human" in tables else {})
    own = {q: {n for n in held if _fold(n) in facts[q]["names"]} for q, held in written.items()}   # those naming its item

    def of_type(q, t):
        f = facts[q]
        if t in held_jobs:                                                   # an occupation: a human who holds it
            return HUMAN in f["classes"] and any(tables[t] in reach[o] for o in f["jobs"])
        return any(tables[t] in reach[c] for c in f["classes"])

    plan = {"keep": [], "replace": [], "move": [], "remove": []}
    for q, name in rows.items():
        if of_type(q, label):
            plan["keep"].append((q, name))
            continue
        meant = {n: max(bearers[n], key=lambda b: (facts[b]["links"], b)) for n in sorted(written[q]) if bearers.get(n)}
        cell = max((n for n, b in meant.items() if b != q and of_type(b, label)), key=lambda n: (facts[meant[n]]["links"], n),
                   default=None)
        if cell and facts[meant[cell]]["links"] > facts[q]["links"]:      # what a cell most often names is of the type
            plan["replace"].append((q, name, meant[cell], cell))
        elif HUMAN in facts[q]["classes"] and people and (cell := next((n for n in sorted(own[q]) if all(    # its item is
                facts[b]["links"] <= facts[q]["links"] for b in bearers.get(n, ()))), None)):          # what a cell most names
            homes = [t for t in sorted(held_jobs) if t != label and of_type(q, t)] or (["human"] if label != "human" else [])
            plan["move" if homes else "remove"].append((q, cell, homes) if homes else (q, name))
        else:
            plan["remove"].append((q, name))
    kept = {q for q, _n in plan["keep"]}
    unnamed = {q: facts[q]["label"] for q in kept if not rows[q] and facts[q]["label"]}     # a kept row with no name
    return plan, kept, unnamed


def verify(label, apply=False):
    """Check every row of knowledgebase."<label>" against Wikidata and correct the table.

    A row is right when its item is of the table's type: an occupation (a type that is, or lies under, occupation) is
    a human's who holds it (P106, through subclasses); any other type is the item's class, through subclasses. The
    tables were filled until 2026-09-04 by serving's request-time lazy fill, which wrote each cell's resolved item into
    the table its column was routed to and never checked the item: knowledgebase."politician" held fifteen football
    coaches, "musician" Ottoman sultans and film directors (DECISIONS.md, 2026-12-03). A wrong row (``decide``) is
      replaced  by what one of its cells (a word's surface: the cell as a sheet wrote it) most often names, the item
                bearing it as its label with the most sitelinks, when that item is of the type and better known than the
                row's: "Curtis Martin", an obscure namesake, by Curtis Martin the running back; "Aaron Crow" by the
                pitcher, not the obscure Aaron Crowley it had reached;
      moved     to every other person table of ours it belongs to (an occupation table it holds, else human), when it is
                a human, one of its cells is a name of it, and no item bearing that name is better known: Celine Dion to
                musician, Murad II to politician;
      removed   otherwise: a cell "Sultan" or "Anastasia" most often names a title or a given name, not the obscure
                person it reached.
    A word of the table that is no name of its row's item (a label or alias in any language) is removed: "2nd" for
    Robert Peel, "Muazzez" for the singer Muazzez Abaci. Prints the plan; ``apply`` writes it: the rows put in place
    first, each by ensure_entity (fetches its row, registers the cell or name as its word), then the deletes in one short
    transaction, so a failure part way deletes nothing and a rerun resumes. No connection is held across Wikidata
    reads."""
    conn = _pg(); conn.autocommit = True; cur = conn.cursor()
    cur.execute('SELECT qid FROM knowledgebase."types" WHERE label=%s', (label,))
    found = cur.fetchone()
    if not found:
        raise SystemExit(f"{label!r} is no type of knowledgebase.types")
    type_qid = found[0]
    cur.execute(f'SELECT qid, name FROM knowledgebase."{label}" ORDER BY qid')                     # nosec B608: a table name
    rows = dict(cur.fetchall())
    cur.execute('SELECT id, surface, canonical, qid FROM knowledgebase."words" WHERE type=%s ORDER BY id', (label,))
    words = [dict(zip(("id", "surface", "canonical", "qid"), r)) for r in cur.fetchall()]
    cur.execute("SELECT label, qid FROM knowledgebase.types WHERE label IN "
                "(SELECT table_name FROM information_schema.tables WHERE table_schema='knowledgebase')")
    tables = dict(cur.fetchall())
    conn.close()                                                             # no connection is held across Wikidata reads

    kinds = {}                                                               # each table's type: its classes and parents
    for b in wdqs(f"SELECT ?t ?c WHERE {{ VALUES ?t {{ {' '.join('wd:' + q for q in tables.values())} }} "
                  "?t wdt:P31|wdt:P279 ?c }", timeout=60):
        kinds.setdefault(qid_of(V(b, "t")), set()).add(qid_of(V(b, "c")))
    above = _ancestors({c for held in kinds.values() for c in held})
    held_jobs = {t for t, q in tables.items() if any(OCCUPATION in above[c] for c in kinds.get(q, ()))}   # occupation tables
    occupation = label in held_jobs
    facts = _items(sorted(rows))
    written = {q: set() for q in rows}                                       # the cells that reached it, as written
    for w in words:
        if w["qid"] in written and w["surface"]:
            written[w["qid"]].add(w["surface"])
    for q, n in rows.items():
        if not written[q] and n:
            written[q].add(n)                                                # a row no cell reached: its own name
    bearers = _bearers({n for held in written.values() for n in held})
    more = sorted({b for held in bearers.values() for b in held} - set(facts))
    facts.update(_items(more))
    reach = _ancestors({c for f in facts.values() for c in f["classes"] | f["jobs"]})

    plan, kept, unnamed = decide(label, rows, written, facts, bearers, reach, tables, held_jobs)
    people = {t: tables[t] for t in held_jobs} | ({"human": HUMAN} if "human" in tables else {})   # their types' items
    stale = [w for w in words if w["qid"] not in kept or _fold(w["surface"]) not in facts[w["qid"]]["names"]]
    print(f'knowledgebase."{label}" ({type_qid}{", an occupation" if occupation else ""}): {len(rows)} rows', flush=True)
    print(f"  keep {len(plan['keep'])}:", "; ".join(n or q for q, n in plan["keep"]))
    print(f"  replace {len(plan['replace'])}:", "; ".join(f"{n} ({q} -> {b} for the cell {c!r}, {facts[b]['links']} sitelinks)"
                                                         for q, n, b, c in plan["replace"]))
    print(f"  move {len(plan['move'])}:", "; ".join(f"{n} -> {', '.join(h)}" for q, n, h in plan["move"]))
    print(f"  name {len(unnamed)}:", "; ".join(f"{q} -> {n}" for q, n in unnamed.items()))
    print(f"  remove {len(plan['remove'])}:", "; ".join(f"{n} ({q})" for q, n in plan["remove"]))
    print(f"  words removed {len(stale)} of {len(words)}:",
          "; ".join(f"{w['surface']!r}" + (f" ({w['canonical']})" if w["qid"] in kept else "") for w in stale), flush=True)
    if not apply:
        print("  (a dry run: --apply writes it)", flush=True)
        return plan
    for _q, _n, better, cell in plan["replace"]:                           # the rows in their place first: a failure here
        ensure_entity(better, type_qid, cell)                                # deletes nothing, and a rerun resumes
    for q, cell, homes in plan["move"]:                                    # registered under the cell that names it
        for home in homes:
            ensure_entity(q, people[home], cell)
    gone = sorted({q for q, *_rest in plan["replace"] + plan["move"] + plan["remove"]})
    conn = _pg(); cur = conn.cursor()
    cur.execute(f'DELETE FROM knowledgebase."{label}" WHERE qid = ANY(%s)', (gone,))                 # nosec B608: a table name
    cur.execute('DELETE FROM knowledgebase."words" WHERE type=%s AND id = ANY(%s)', (label, [w["id"] for w in stale]))
    for q, n in unnamed.items():
        cur.execute(f'UPDATE knowledgebase."{label}" SET name=%s WHERE qid=%s AND name IS NULL', (n, q))   # nosec B608
    conn.commit()
    conn.autocommit = True
    register_words(conn.cursor(), label)                                     # a kept row left with no word gets its name
    conn.close()
    print(f'  applied: {len(gone)} rows and {len(stale)} words removed from "{label}", {len(plan["replace"])} rows put in '
          f'their place, {sum(len(h) for _q, _n, h in plan["move"])} rows written to the tables they belong to', flush=True)
    return plan


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--qid"); ap.add_argument("--label", required=True)
    ap.add_argument("--verify", action="store_true", help="check the table's rows against Wikidata and print the fix")
    ap.add_argument("--apply", action="store_true", help="with --verify: write the fix")
    ap.add_argument("--max", type=int, default=1000); ap.add_argument("--show", action="store_true")
    ap.add_argument("--schema-only", action="store_true", help="create the faithful table without populating rows")
    ap.add_argument("--lazy", help="explicitly find this value in Wikidata and sync it + register its word")
    ap.add_argument("--words", action="store_true", help="only register the words of the table's rows that have none")
    a = ap.parse_args()

    if a.verify:
        verify(a.label, a.apply); return 0
    if a.lazy:
        lazy_resolve(a.lazy, a.qid, a.label); return 0
    if a.words:
        conn = _pg(); conn.autocommit = True
        register_words(conn.cursor(), a.label); return 0

    print(f"discovering Wikidata schema for {a.label} ({a.qid})...", flush=True)
    props = discover(a.qid)
    print("  faithful columns:", [c for _p, c, _l, _t in props], flush=True)
    if not props:
        print("  no real-attribute properties (abstract type?) — skipped"); return 0

    if a.schema_only:                                          # prepare the table; row population remains an offline step
        conn = _pg(); conn.autocommit = True; cur = conn.cursor()
        ensure_table(cur, a.label, props)
        print(f'  CREATED (schema only) knowledgebase."{a.label}" ({len(props)} property columns) — no rows populated', flush=True)
        return 0

    rows = fetch(a.qid, props, a.max)
    print(f"  fetched {len(rows)} instances", flush=True)

    conn = _pg(); conn.autocommit = True; cur = conn.cursor()
    tbl = a.label
    coldefs = ['"qid" TEXT PRIMARY KEY', '"name" TEXT'] + [f'"{c}" TEXT' for _p, c, _l, _t in props]
    cur.execute(f'DROP TABLE IF EXISTS knowledgebase."{tbl}"')
    cur.execute(f'CREATE TABLE knowledgebase."{tbl}" ({", ".join(coldefs)})')
    cols = ["qid", "name"] + [c for _p, c, _l, _t in props]
    ins = f'INSERT INTO knowledgebase."{tbl}" ({", ".join(chr(34)+c+chr(34) for c in cols)}) VALUES ({", ".join(["%s"]*len(cols))}) ON CONFLICT (qid) DO NOTHING'
    for r in rows:
        cur.execute(ins, [str(r.get(c)) if r.get(c) is not None else None for c in cols])
    cur.execute(f'SELECT COUNT(*) FROM knowledgebase."{tbl}"')
    print(f'  CREATED knowledgebase."{tbl}" ({", ".join(cols)}) = {cur.fetchone()[0]} rows', flush=True)
    register_words(cur, tbl)
    if a.show:
        cur.execute(f'SELECT * FROM knowledgebase."{tbl}" ORDER BY name LIMIT 4')
        for r in cur.fetchall():
            print("   ", r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
