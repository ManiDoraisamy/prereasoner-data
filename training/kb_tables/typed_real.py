"""Real table columns for the typed column head (training/kb_tables/typed_columns.py), labelled by the Wikipedia article
each cell links to: WikiTableQuestions' training tables that no dev or test question reads (regress/eval_sets.py),
which write cells as tables do ("Puma[93]", "Liverpool (Walton)") under the headers tables have.

A cell's entity. The dataset keeps each table's HTML beside its csv, with the links its cells had on Wikipedia. A cell
means the article it links to when one link's text is the cell's own text or its head field (engine/kb_columns.py
head_field: "Liverpool" in "Liverpool (Walton)"). A link to a section, to a page outside the articles, or to a page that
lists or disambiguates others names no entity. A csv cell is matched to its HTML cell by its text without its bracketed
marks; a text the table links to two articles is left unknown. Until 2026-12-03 each cell's NAME was looked up and read
as its best-known bearer: "Surface: Carpet; Clay; Hard" was a column of municipalities, "College: Wisconsin; Georgia;
Penn State" of U.S. states and "Nationality: Belgian; Irish" of languages.

A column is read as serving reads one: three or more filled cells, no surrogate key, half its distinct cells TEXT
(engine/kb_columns.py key_role, names_entities). It is labelled when half its distinct cells (CELLS at most), three at
least, have an entity: each type by typed_columns.column_targets over its entities' types (Labels.item_types). A type
whose knowledgebase table holds a cell's text as a word is never a no on it: "Opponent: Lebanon; India; Bahrain" links
to national teams and names countries, which the column can still join. A column whose entities hold none of the
types is labelled too, 0 on each: a real column of none.

  links EXP      EXP/link_items.jsonl (each linked title's item: its classes, occupations and sitelinks), and the class
                 and occupation parents they need (EXP/closure_classes.json, closure_occupations.json)
  label EXP      EXP/real_columns.jsonl: each labelled column's table, header, text (engine/kb_columns.py typing_text),
                 targets, and the count of columns skipped and why
  prominent EXP  EXP/prominent.jsonl: each type's best-known items (their names, the place each lies in)
  names EXP      EXP/real_items.jsonl (the items bearing each best-known item's name), EXP/prominent_types.jsonl
  draw EXP       EXP/draws.jsonl, bearers.jsonl: the names of a type the labels' draws hold none of

usage: python -m training.kb_tables.typed_real links|label|prominent|names|draw EXP --labels LABELS"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path

CELLS = 60                 # distinct cells of a column read at most
BATCH = 100                # names a label query asks about
TITLES = 50                # titles one Wikipedia query resolves
ITEMS = 150                # items one Wikidata query describes
THREADS = 3
DEPTH = 3
NAMES = "real_items.jsonl"
LINKS = "link_items.jsonl"
PROMINENT, PROMINENT_LINKS = 1500, 20
SKIP_PROMINENT = {"Q5", "Q215627", "Q7239", "Q16521"}   # human, person, organism, taxon: millions of items, no ordering in time
NOTES = re.compile(r"\s*(\[[^\]]*\]|\([^)]*\))\s*$")      # a bracketed mark or a parenthesis that ends a cell
MARK = re.compile(r"\[[^\]]*\]")                          # a bracketed mark anywhere in a cell
ARTICLE = re.compile(r"^(?:https?:)?//en\.wikipedia\.org/wiki/([^#?]+)$")
NAMESPACES = {"file", "image", "media", "category", "help", "wikipedia", "special", "template", "portal", "talk", "user",
              "draft", "module", "book", "wp", "mos"}     # MediaWiki's own page kinds: none is an article
INTERNAL = "Q17442446"     # Wikimedia internal item: a page that lists or disambiguates others names no entity
WIKIPEDIA = "https://en.wikipedia.org/w/api.php"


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


def key(text: str) -> str:
    """A cell's text as it is matched between a table's csv and its HTML: its bracketed marks dropped, its spaces
    collapsed, its case folded."""
    return " ".join(MARK.sub("", text).split()).casefold()


class _Cells(HTMLParser):
    """Each table cell's text and the article links inside it: [(text, [(title, link text)])]."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.cells: list[tuple[str, list[tuple[str, str]]]] = []
        self._text: list[str] | None = None
        self._links: list[list] = []
        self._open: list | None = None

    def handle_starttag(self, tag, attrs):
        held = dict(attrs)
        if tag in ("td", "th"):
            self._text, self._links, self._open = [], [], None
        elif self._text is None:
            return
        elif tag == "br":
            self._text.append("\n")
        elif tag == "a":
            found = ARTICLE.match(held.get("href") or "")
            title = urllib.parse.unquote(found.group(1)).replace("_", " ") if found else ""
            self._open = [title, []] if title and title.partition(":")[0].casefold() not in NAMESPACES else None

    def handle_endtag(self, tag):
        if tag == "a" and self._open is not None:
            self._links.append((self._open[0], "".join(self._open[1])))
            self._open = None
        elif tag in ("td", "th") and self._text is not None:
            self.cells.append(("".join(self._text), [(title, text) for title, text in self._links if text.strip()]))
            self._text = None

    def handle_data(self, data):
        if self._text is not None:
            self._text.append(data)
            if self._open is not None:
                self._open[1].append(data)


def linked(page: str) -> dict[str, str]:
    """{a cell's key: the article it links to} for one table's HTML: a cell with one link whose text is the cell's own
    or its head field. A table links a name where it first stands and often not again, so a cell without a link takes
    the article its text is linked to elsewhere in the table; a text linked to two articles is left out."""
    from engine.kb_columns import head_field
    parser = _Cells()
    parser.feed(page)
    found: dict[str, set[str]] = {}
    for text, links in parser.cells:
        own = key(text)
        if not own:
            continue
        head = key(head_field(MARK.sub("", text)))
        names = {title for title, shown in links if key(shown) in (own, head)}
        if names:
            found.setdefault(own, set()).update(names)
    return {own: next(iter(titles)) for own, titles in found.items() if len(titles) == 1}


def read_csv(path: Path) -> list[list[str]]:
    """The dataset's csv, read as regress/eval_sets.py reads it: a quote inside a quoted cell is written \\"."""
    with open(path, encoding="utf-8", newline="") as source:
        return list(csv.reader(source, escapechar="\\", doublequote=False))


def blank_header(at: int) -> str:
    """A blank header's name, as the clients' importer names it (web/public/lib/workbook-import.js): "Column A"."""
    letters = ""
    at += 1
    while at:
        at, rest = divmod(at - 1, 26)
        letters = chr(65 + rest) + letters
    return f"Column {letters}"


def training_tables() -> list[str]:
    """WikiTableQuestions' tables no dev or test question reads."""
    from regress import eval_sets
    dev = {r["context"] for r in eval_sets._wtq_rows("random-split-1-dev.tsv")}
    test = {r["context"] for r in eval_sets._wtq_rows("pristine-unseen-tables.tsv")}
    return sorted({r["context"] for r in eval_sets._wtq_rows("training.tsv")} - dev - test)


def columns() -> list[dict]:
    """Every column of those tables serving would read: its table, header, cells, and each distinct cell's article."""
    from engine.kb_columns import key_role, names_entities
    from regress import eval_sets
    root = eval_sets._wtq_root()
    out = []
    for context in training_tables():
        rows = read_csv(root / context)
        page = (root / context).with_suffix(".html")
        if len(rows) < 4 or not page.exists():
            continue
        articles = linked(page.read_text(encoding="utf-8"))
        for at, header in enumerate(rows[0]):
            cells = [row[at].strip() for row in rows[1:] if at < len(row) and row[at].strip()]
            if len(cells) < 3 or key_role(cells) or not names_entities(cells):
                continue
            distinct = list(dict.fromkeys(cells))[:CELLS]
            out.append({"table": context, "header": header.strip() or blank_header(at), "cells": cells,
                        "articles": {cell: articles[key(cell)] for cell in distinct if key(cell) in articles}})
    return out


def _get(url: str, params: dict, tries: int = 4) -> dict:
    from db.sync.sync_wikidata import UA
    query = urllib.parse.urlencode(params).encode("utf-8")
    for attempt in range(tries):
        try:
            request = urllib.request.Request(url, data=query, headers={"User-Agent": UA})
            with urllib.request.urlopen(request, timeout=60) as reply:
                return json.load(reply)
        except Exception:                                                # noqa: BLE001 - retried, then raised
            if attempt == tries - 1:
                raise
            time.sleep(5 * (attempt + 1) ** 2)
    raise RuntimeError("unreachable")


def items_of_titles(titles: list[str]) -> dict[str, str | None]:
    """{title: the Wikidata item of the article it names (through its redirect), or None} for one batch."""
    reply = _get(WIKIPEDIA, {"action": "query", "format": "json", "formatversion": "2", "redirects": "1",
                             "prop": "pageprops", "ppprop": "wikibase_item", "titles": "|".join(titles)})["query"]
    step = {}
    for moved in (reply.get("normalized") or []) + (reply.get("redirects") or []):
        if not moved.get("tofragment"):                                  # a redirect to a section names no entity
            step[moved["from"]] = moved["to"]
    skipped = {moved["from"] for moved in reply.get("redirects") or [] if moved.get("tofragment")}
    item = {page["title"]: (page.get("pageprops") or {}).get("wikibase_item") for page in reply.get("pages") or []}
    out = {}
    for title in titles:
        at, seen = title, set()
        while at in step and at not in seen:
            seen.add(at)
            at = step[at]
        out[title] = None if at in skipped else item.get(at)
    return out


def describe(qids: list[str]) -> dict[str, dict]:
    """{item: its label (English, else the language-neutral one: NAME_LANGUAGES), classes (P31), occupations (P106),
    sitelinks} for one batch."""
    from db.sync.sync_wikidata import NAME_LANGUAGES, V, qid_of, wdqs
    values = " ".join("wd:" + q for q in qids)
    out = {q: {"label": None, "classes": set(), "occupations": set(), "links": 0} for q in qids}
    languages = ", ".join(json.dumps(language) for language in NAME_LANGUAGES)
    for b in wdqs(f"SELECT ?item ?c ?o ?links ?label (LANG(?label) AS ?g) WHERE {{ VALUES ?item {{ {values} }} "
                  "OPTIONAL { ?item wdt:P31 ?c } OPTIONAL { ?item wdt:P106 ?o } OPTIONAL { ?item wikibase:sitelinks ?links } "
                  f"OPTIONAL {{ ?item rdfs:label ?label FILTER(LANG(?label) IN ({languages})) }} }}", timeout=90):
        held = out[qid_of(V(b, "item"))]
        if V(b, "label") and (held["label"] is None or V(b, "g") == NAME_LANGUAGES[0]):
            held["label"] = V(b, "label")
        held["links"] = int(V(b, "links") or 0)
        if V(b, "c"):
            held["classes"].add(qid_of(V(b, "c")))
        if V(b, "o"):
            held["occupations"].add(qid_of(V(b, "o")))
    return {q: {"label": h["label"], "classes": sorted(h["classes"]), "occupations": sorted(h["occupations"]), "links": h["links"]}
            for q, h in out.items()}


def parents(held: dict[str, list[str]], frontier: set[str], what: str) -> None:
    """``held`` grown by the subclass parents (P279) of ``frontier`` and of theirs, DEPTH steps up."""
    from db.sync.sync_wikidata import V, qid_of, wdqs
    for step in range(DEPTH):
        missing = sorted(c for c in frontier if c not in held)
        for at in range(0, len(missing), 150):
            part = missing[at:at + 150]
            found: dict[str, set] = {c: set() for c in part}
            for b in wdqs(f"SELECT ?c ?p WHERE {{ VALUES ?c {{ {' '.join('wd:' + c for c in part)} }} ?c wdt:P279 ?p . }}", timeout=90):
                found[qid_of(V(b, "c"))].add(qid_of(V(b, "p")))
            held.update({c: sorted(p) for c, p in found.items()})
        print(f"  {what} parents, step {step + 1}: {len(missing)} fetched", flush=True)
        frontier = {p for c in frontier for p in held.get(c, ())}


def closures(exp: Path, labels_dir: Path, classes: set[str], occupations: set[str]) -> None:
    """EXP's class and occupation parents (the labels' own to begin with), grown to hold these."""
    for name, frontier, what in (("closure_classes.json", classes | {INTERNAL}, "class"),
                                 ("closure_occupations.json", occupations, "occupation")):
        path = exp / name
        held = json.loads((path if path.exists() else labels_dir / name).read_text(encoding="utf-8"))
        parents(held, set(frontier), what)
        path.write_text(json.dumps(held), encoding="utf-8", newline="\n")


def links(exp: Path, labels_dir: Path) -> None:
    exp.mkdir(parents=True, exist_ok=True)
    titles = sorted({title for column in columns() for title in column["articles"].values()})
    path = exp / LINKS
    known = {}
    if path.exists():
        for row in map(json.loads, path.open(encoding="utf-8")):
            known[row["title"]] = row
    left = [title for title in titles if title not in known]
    print(f"{len(titles)} linked titles, {len(left)} to resolve", flush=True)
    with path.open("a", encoding="utf-8", newline="\n") as sink:
        for at in range(0, len(left), TITLES):
            part = left[at:at + TITLES]
            for title, qid in items_of_titles(part).items():
                known[title] = {"title": title, "qid": qid}
                sink.write(json.dumps(known[title], ensure_ascii=False) + "\n")
            sink.flush()
            if at % (TITLES * 100) == 0:
                print(f"  titles {at + len(part)}/{len(left)}", flush=True)
    items_path = exp / "items.jsonl"
    described = {json.loads(line)["qid"] for line in items_path.open(encoding="utf-8")} if items_path.exists() else set()
    qids = sorted({row["qid"] for row in known.values() if row.get("qid")} - described)
    print(f"{len(described) + len(qids)} items, {len(qids)} to describe", flush=True)
    lock = threading.Lock()
    with items_path.open("a", encoding="utf-8", newline="\n") as sink, ThreadPoolExecutor(THREADS) as pool:
        done = 0
        for found in pool.map(describe, [qids[at:at + ITEMS] for at in range(0, len(qids), ITEMS)]):
            with lock:
                for qid, held in found.items():
                    sink.write(json.dumps({"qid": qid, **held}, ensure_ascii=False) + "\n")
                sink.flush()
            done += len(found)
            if done % (ITEMS * 20) == 0:
                print(f"  items {done}/{len(qids)}", flush=True)
    rows = [json.loads(line) for line in items_path.open(encoding="utf-8")]
    closures(exp, labels_dir, {c for row in rows for c in row["classes"]}, {o for row in rows for o in row["occupations"]})


def label(exp: Path, labels_dir: Path) -> None:
    from engine.kb_columns import typing_text
    from training.kb_tables.typed_columns import WORDS, Labels, column_targets
    labels = Labels(labels_dir, exp, WORDS)
    item_of = {row["title"]: row["qid"] for row in map(json.loads, (exp / LINKS).open(encoding="utf-8")) if row.get("qid")}
    described = {row["qid"]: row for row in map(json.loads, (exp / "items.jsonl").open(encoding="utf-8"))}
    skipped, out = Counter(), []
    for column in columns():
        distinct = list(dict.fromkeys(column["cells"]))[:CELLS]
        entities, words = [], []
        for cell in distinct:
            held = described.get(item_of.get(column["articles"].get(cell, "")) or "")
            if held is None or not held["classes"] or labels.internal(held["classes"]):
                continue                                                 # no article, no item, or a page that lists others
            entities.append([labels.item_types(held["classes"], held["occupations"], held["qid"])])
            words.append(labels.spelled(cell) | labels.spelled(bare(cell)))   # a table the cell's text is a word of
        if len(entities) < max(3, 0.5 * len(distinct)):
            skipped["under half its cells linked to an entity"] += 1
            continue
        targets = column_targets(entities, None, labels.order, words)
        out.append({"table": column["table"], "header": column["header"], "text": typing_text(column["header"], column["cells"]),
                    "targets": targets, "known": len(entities), "cells": len(distinct)})
    with (exp / "real_columns.jsonl").open("w", encoding="utf-8", newline="\n") as sink:
        for row in out:
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"{len(out)} real columns labelled ({sum(1 not in row['targets'].values() for row in out)} of none); skipped {dict(skipped)}")
    print("columns each type is 1 on:", Counter(t for row in out for t, v in row["targets"].items() if v == 1).most_common(60))


def draw(exp: Path, labels_dir: Path, limit: int = 3000) -> None:
    """The names of each type the labels' draws hold none of (a draw the query service refused: chemical compound on
    2026-12-02): English labels of up to ``limit`` direct instances of its class (EXP/draws.jsonl), and the items
    bearing each (EXP/bearers.jsonl), with the parents their classes need."""
    from db.sync.sync_wikidata import NAME_LANGUAGES, V, wdqs
    languages = ", ".join(json.dumps(language) for language in NAME_LANGUAGES)
    held = json.loads((labels_dir / "types.json").read_text(encoding="utf-8"))["types"]
    drawn_of = Counter()
    for row in map(json.loads, (labels_dir / "draws.jsonl").open(encoding="utf-8")):
        if row["source"] != "confuser":
            drawn_of[row["of"]] += len(row["names"])
    path = exp / "draws.jsonl"
    done = {json.loads(line)["of"] for line in path.open(encoding="utf-8")} if path.exists() else set()
    with path.open("a", encoding="utf-8", newline="\n") as sink:
        for kind in held:
            if drawn_of[kind["type"]] or kind["type"] in done:
                continue
            rows = wdqs(f'SELECT DISTINCT ?label WHERE {{ ?item wdt:P31 wd:{kind["qid"]} . ?item rdfs:label ?label . '
                        f'FILTER(LANG(?label) IN ({languages})) }} LIMIT {limit}', timeout=120)
            found = sorted({V(b, "label") for b in rows if V(b, "label")})
            sink.write(json.dumps({"source": "wikidata", "of": kind["type"], "names": found}, ensure_ascii=False) + "\n")
            print(f"  {kind['type']}: {len(found)} names", flush=True)
    wanted = sorted({name for row in map(json.loads, path.open(encoding="utf-8")) for name in row["names"] if 2 <= len(name) <= 80})
    kept = exp / "bearers.jsonl"
    asked = {json.loads(line)["name"] for line in kept.open(encoding="utf-8")} if kept.exists() else set()
    left = [name for name in wanted if name not in asked]
    print(f"{len(wanted)} names, {len(left)} to look up", flush=True)
    with kept.open("a", encoding="utf-8", newline="\n") as sink:
        for at in range(0, len(left), BATCH):
            part = left[at:at + BATCH]
            found = bearers(part)
            for name in part:
                sink.write(json.dumps({"name": name, "bearers": [[classes, jobs] for classes, jobs, _links in found[name]]},
                                      ensure_ascii=False) + "\n")
            sink.flush()
    rows = [json.loads(line) for line in kept.open(encoding="utf-8")]
    closures(exp, labels_dir, {c for row in rows for item in row["bearers"] for c in item[0]},
             {o for row in rows for item in row["bearers"] for o in item[1]})


def bearers(names: list[str]) -> dict[str, list[list]]:
    """{name: [[its item's classes (P31), its occupations (P106), its sitelinks], ...]} by label, English or the
    language-neutral one (NAME_LANGUAGES): Timbaland's one label is the latter."""
    from db.sync.sync_wikidata import NAME_LANGUAGES, V, qid_of, wdqs
    values = " ".join(json.dumps(name, ensure_ascii=False) + "@" + language for name in names for language in NAME_LANGUAGES)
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


def names(exp: Path, labels_dir: Path) -> None:
    """The items bearing each best-known item's name (EXP/real_items.jsonl), and each best-known item's types: those of
    its bearer of the type it was drawn of with the most sitelinks, beside those of any bearer (prominent_types.jsonl)."""
    from training.kb_tables.typed_columns import TABLE_CLASS, WORDS, Labels
    wanted = {name for row in map(json.loads, (exp / "prominent.jsonl").open(encoding="utf-8")) for name, _place in row["names"]}
    path = exp / NAMES
    asked = {json.loads(line)["name"] for line in path.open(encoding="utf-8")} if path.exists() else set()
    left = sorted(n for n in wanted if 2 <= len(n) <= 80 and n not in asked)
    print(f"{len(wanted)} names, {len(left)} to look up", flush=True)
    with path.open("a", encoding="utf-8", newline="\n") as sink, ThreadPoolExecutor(THREADS) as pool:
        def ask(part):
            try:
                return part, bearers(part)
            except Exception as error:                                   # noqa: BLE001 - left for a rerun
                print(f"  {len(part)} names: {type(error).__name__}; left for a rerun", flush=True)
                return part, None
        for part, found in pool.map(ask, [left[at:at + BATCH] for at in range(0, len(left), BATCH)]):
            if found is not None:
                for name in part:
                    sink.write(json.dumps({"name": name, "bearers": found[name]}, ensure_ascii=False) + "\n")
                sink.flush()
    held = {}
    for row in map(json.loads, path.open(encoding="utf-8")):
        held[row["name"]] = row["bearers"]
    closures(exp, labels_dir, {c for found in held.values() for item in found for c in item[0]},
             {o for found in held.values() for item in found for o in item[1]})
    labels = Labels(labels_dir, exp, WORDS)
    with (exp / "prominent_types.jsonl").open("w", encoding="utf-8", newline="\n") as sink:
        for row in map(json.loads, (exp / "prominent.jsonl").open(encoding="utf-8")):
            for name, _place in row["names"]:
                rows = labels.spelled(name) & set(TABLE_CLASS)           # a word of the state table is a state
                items = [((sure | rows, possible | rows), links) for (sure, possible), links in
                         ((labels.item_types(classes, jobs), links) for classes, jobs, links in held.get(name, ()))]
                mine = [item for item in items if row["of"] in item[0][0]]
                if not mine:
                    continue
                sure, possible = max(mine, key=lambda item: item[1])[0]
                every = frozenset().union(*(found[1] for found, _links in items))
                sink.write(json.dumps({"name": name, "of": row["of"], "sure": sorted(sure), "possible": sorted(possible | every)},
                                      ensure_ascii=False) + "\n")


def prominent(exp: Path, labels_dir: Path) -> None:
    """The best-known items of each type: up to PROMINENT of the items whose class is the type's or a direct subclass
    of it, with PROMINENT_LINKS sitelinks or more, the most first, each with its English label and the label of the
    place it lies in (P131), if any. A drawn name is an obscure item more often than not ("Walkden Farm" for a business);
    a table names the known ones ("Nike", "Toyota"). EXP/prominent.jsonl: {"of", "names": [[label, place or null]]};
    a type whose query the service cannot answer in time is left out (its best-known items come from the
    knowledgebase's words where it has a table)."""
    from db.sync.sync_wikidata import NAME_LANGUAGES, V, wdqs
    languages = ", ".join(json.dumps(language) for language in NAME_LANGUAGES)
    types = json.loads(((exp / "types.json") if (exp / "types.json").exists() else labels_dir / "types.json").read_text(encoding="utf-8"))["types"]
    path = exp / "prominent.jsonl"
    done = {json.loads(line)["of"] for line in path.open(encoding="utf-8")} if path.exists() else set()
    with path.open("a", encoding="utf-8", newline="\n") as sink:
        for held in types:
            if held["type"] in done or held["qid"] in SKIP_PROMINENT:
                continue
            query = (f"SELECT ?item ?label ?links ?place WHERE {{ {{ ?item wdt:P31 wd:{held['qid']} }} UNION "
                     f"{{ ?c wdt:P279 wd:{held['qid']} . ?item wdt:P31 ?c }} ?item wikibase:sitelinks ?links . "
                     f"FILTER(?links >= {PROMINENT_LINKS}) ?item rdfs:label ?label FILTER(LANG(?label) IN ({languages})) "
                     f"OPTIONAL {{ ?item wdt:P131 ?p . ?p rdfs:label ?place FILTER(LANG(?place) IN ({languages})) }} }} "
                     f"ORDER BY DESC(?links) LIMIT {PROMINENT * 2}")
            try:
                rows = wdqs(query, timeout=120, retries=2)
            except Exception as error:                                   # noqa: BLE001 - the type is left out
                print(f"  {held['type']}: {type(error).__name__}, left out", flush=True)
                continue
            found: dict[str, str | None] = {}
            for b in rows:
                label = V(b, "label")
                if label and label not in found and len(found) < PROMINENT:
                    found[label] = V(b, "place")
            sink.write(json.dumps({"of": held["type"], "names": [[n, p] for n, p in found.items()]}, ensure_ascii=False) + "\n")
            sink.flush()
            print(f"  {held['type']}: {len(found)} best-known items", flush=True)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("links", "label", "prominent", "names", "draw"))
    parser.add_argument("exp", type=Path)
    parser.add_argument("--labels", type=Path, required=True)
    args = parser.parse_args(argv)
    {"links": links, "label": label, "prominent": prominent, "names": names, "draw": draw}[args.step](args.exp, args.labels)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
