"""Check the mark's sample's sources against every earlier fresh set (fresh dev's rounds, the judge half, the frozen
set, the unseen set, the never-read set), from those sets' own records: no source here is on a host, at a url or a
landing page, of a Socrata view or of a file-name pattern (digits masked) that an earlier set holds, and no file here
has the sha256 of a file an earlier set holds. Writes work/overlap_check.json; prints counts only.
Usage (from the dataset root): python -I scripts/check_overlap.py"""
import importlib.util
import json
import os
import re
import sys
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SETS = os.path.dirname(ROOT)
EARLIER = ("fresh_dev", "fresh_unread", "fresh_frozen", "fresh_judge", "fresh_unseen")
sys.path.insert(0, HERE)
from sources import records  # noqa: E402


def view_id(url):
    m = re.search(r"/(?:api/views|resource|d)/([a-z0-9]{4}-[a-z0-9]{4})", url or "")
    return m.group(1) if m else None


def base_name(url):
    return re.sub(r"\d", "#", (url or "").split("?")[0].rstrip("/").rsplit("/", 1)[-1].lower())


def earlier_sources(name):
    """(url, landing page, zip member, sha256) of everything a set's records name: its sources, its manifest, its
    downloads and its other work lists of sources."""
    rows, root = [], os.path.join(SETS, name)
    path = os.path.join(root, "scripts", "sources.py")
    if os.path.exists(path):
        spec = importlib.util.spec_from_file_location("sources_of_" + name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        rows += [(rec["url"], rec.get("landing_page"), rec.get("member"), None) for rec in mod.records()]
    path = os.path.join(root, "manifest.json")
    if os.path.exists(path):
        rows += [(s.get("url"), s.get("landing_page"), s.get("zip_member"), s.get("sha256"))
                 for s in json.load(open(path, encoding="utf-8")).get("sources", [])]
    path = os.path.join(root, "work", "downloads.json")
    if os.path.exists(path):
        rows += [(None, None, None, d.get("sha256")) for d in json.load(open(path, encoding="utf-8")).values()]
    for extra in ("used_sources.json", "sources.json", "candidates.json", "rejected_downloads.json"):
        path = os.path.join(root, "work", extra)
        if not os.path.exists(path):
            continue
        held = json.load(open(path, encoding="utf-8"))

        def walk(v):
            if isinstance(v, dict):
                if any(k in v for k in ("url", "landing_page")):
                    rows.append((v.get("url"), v.get("landing_page"), v.get("zip_member") or v.get("member"), v.get("sha256")))
                for x in v.values():
                    walk(x)
            elif isinstance(v, list):
                for x in v:
                    walk(x)
            elif isinstance(v, str) and v.startswith("http"):
                rows.append((v, None, None, None))
        walk(held)
        if isinstance(held, dict):
            rows += [("https://" + host + "/", None, None, None) for host in held.get("hosts", []) or []]
    return rows


used = {"hosts": set(), "urls": set(), "landing_pages": set(), "views": set(), "names": set(), "sha256": set()}
counted = {}
for name in EARLIER:
    rows = earlier_sources(name)
    counted[name] = len(rows)
    for url, page, member, sha in rows:
        for u in (url, page):
            if isinstance(u, str) and u.startswith("http"):
                used["hosts"].add(urlparse(u).netloc.lower())
                if view_id(u):
                    used["views"].add(view_id(u))
        if isinstance(url, str) and url:
            used["urls"].add(url)
            if not view_id(url):
                used["names"].add(base_name(url))
        if isinstance(page, str) and page:
            used["landing_pages"].add(page)
        if isinstance(member, str) and member:
            used["names"].add(re.sub(r"\d", "#", member.lower()))
        if sha:
            used["sha256"].add(sha)
used["names"].discard("")

listed = {c["id"]: c for c in json.load(open(os.path.join(ROOT, "work", "listed.json"), encoding="utf-8"))}
downloads_path = os.path.join(ROOT, "work", "downloads.json")
downloads = json.load(open(downloads_path, encoding="utf-8")) if os.path.exists(downloads_path) else {}
collisions = {}
for rec in records():
    why = []
    hosts = {urlparse(rec["url"]).netloc.lower(), urlparse(rec["landing_page"] or "").netloc.lower()} - {""}
    catalog = (listed.get(rec["id"]) or {}).get("catalog", "")
    if catalog.startswith("data.json:"):
        hosts.add(catalog.split(":", 1)[1])     # the agency whose catalog lists the file, wherever the file is kept
    if hosts & used["hosts"]:
        why.append("host")
    if rec["url"] in used["urls"]:
        why.append("url")
    if rec["landing_page"] in used["landing_pages"]:
        why.append("landing page")
    if view_id(rec["url"]) and view_id(rec["url"]) in used["views"]:
        why.append("view")
    if not view_id(rec["url"]) and base_name(rec["url"]) in used["names"]:
        why.append("file name")
    if rec["id"] in downloads and downloads[rec["id"]]["sha256"] in used["sha256"]:
        why.append("sha256")
    if why:
        collisions[rec["id"]] = why
by_catalog = {}
for rec in records():
    key = (listed.get(rec["id"]) or {}).get("catalog", "?")
    by_catalog[key] = by_catalog.get(key, 0) + 1
record = {
    "date": "2026-12-28", "sources": len(records()), "downloaded": sum(rec["id"] in downloads for rec in records()),
    "earlier_sets": counted, "earlier": {k: len(v) for k, v in used.items()}, "collisions": collisions, "by_catalog": by_catalog,
    "checked": f"every source was checked against the records of {', '.join(EARLIER)} ({sum(counted.values())} source rows: "
               f"{len(used['hosts'])} hosts, {len(used['urls'])} urls, {len(used['landing_pages'])} landing pages, "
               f"{len(used['views'])} Socrata views, {len(used['names'])} file-name patterns, {len(used['sha256'])} file hashes): "
               "none is on a host, at a url or a landing page, of a view or of a file-name pattern an earlier set holds, a "
               "federal file's agency catalog counted as its host, and no downloaded file has the hash of an earlier set's "
               "(scripts/check_overlap.py, work/overlap_check.json)",
    "chosen": "listed by program on 2026-12-28, no title or content read before the choice (work/listed.json holds each "
              "source's catalog): Socrata's catalog directory for portals no earlier set draws on (tables by page views with "
              "5-30 columns, an open licence named in the portal's metadata and 60-20,000 rows; at most 3 a portal); CKAN "
              "catalogs' XLSX resources, newest first (data.gov.uk under the Open Government Licence, open.canada.ca under "
              "the Open Government Licence - Canada in English, data.qld.gov.au under CC BY 4.0, data.sanantonio.gov; at "
              "most 14 a catalog); federal agencies' data.json catalogs (at most 3 a catalog); at most 2 a publisher; a "
              "CSV of 4 KB to 2.5 MB, an XLSX of 12 KB to 1.2 MB; then a rendering of 4,000 to 70,000 characters",
}
with open(os.path.join(ROOT, "work", "overlap_check.json"), "w", encoding="utf-8", newline="\n") as f:
    json.dump(record, f, indent=1)
print("sources", record["sources"], "downloaded", record["downloaded"], "earlier rows", sum(counted.values()), "collisions", len(collisions),
      sorted({w for why in collisions.values() for w in why}))
sys.exit(1 if collisions else 0)
