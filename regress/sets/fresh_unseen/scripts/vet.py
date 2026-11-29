"""Vet the sourced candidates: the file is the one recorded (bytes, sha256), comes from an allowed official host, parses
as a table of the stated size, and is no edition of something already drawn. Prints one line a candidate and writes
the accepted records. The files are untrusted: parsed only, never executed.
usage: python -I -X utf8 vet.py CANDIDATES_DIR USED_SOURCES.json OUT.json"""
import csv
import hashlib
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

import site; sys.path.append(site.getusersitepackages())
import openpyxl  # noqa: E402

root, used_path, out_path = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
used = json.loads(used_path.read_text(encoding="utf-8"))
used_hosts = {urlparse(u["url"]).netloc.lower() for u in used}
used_hashes = {u["sha256"] for u in used if u.get("sha256")}
MAX_BYTES, MAX_ROWS = 4_500_000, 50_000
accepted, seen_hashes, seen_urls = [], set(), set()
for listing in sorted(root.glob("*.json")):
    for record in json.loads(listing.read_text(encoding="utf-8")):
        problems = []
        path = Path(record.get("file", ""))
        host = urlparse(record.get("url", "")).netloc.lower()
        if not record.get("url", "").startswith("https://"):
            problems.append("not https")
        if not (host.endswith(".gov") or host.endswith(".mil")):
            problems.append(f"host {host} is no federal host")
        if host in used_hosts:
            problems.append(f"host {host} was used by an earlier set")
        if not path.is_file():
            problems.append("file missing")
        else:
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if digest != record.get("sha256"):
                problems.append("sha256 differs from the record")
            if len(data) != record.get("bytes"):
                problems.append("byte count differs from the record")
            if len(data) > MAX_BYTES:
                problems.append("larger than the limit")
            if digest in used_hashes or digest in seen_hashes:
                problems.append("the same file as another source")
            if record.get("url") in seen_urls:
                problems.append("the same url as another candidate")
            sheets = []
            suffix = path.suffix.lower()
            try:
                if suffix == ".xlsx":
                    if data[:2] != b"PK":
                        problems.append("not an xlsx container")
                    else:
                        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
                        for sheet in book.worksheets:
                            rows = columns = 0
                            for row in sheet.iter_rows(values_only=True):
                                filled = [i for i, cell in enumerate(row) if cell not in (None, "")]
                                if filled:
                                    rows += 1
                                    columns = max(columns, filled[-1] + 1)
                            sheets.append({"name": sheet.title, "rows": rows, "columns": columns})
                        book.close()
                elif suffix == ".csv":
                    text = data.decode("utf-8-sig", errors="replace")
                    if text.lstrip()[:1] == "<":
                        problems.append("an HTML page, not a csv")
                    rows = [row for row in csv.reader(text.splitlines()) if any(cell.strip() for cell in row)]
                    sheets.append({"name": path.stem, "rows": len(rows), "columns": max((len(r) for r in rows), default=0)})
                else:
                    problems.append(f"extension {suffix} is not taken")
            except Exception as error:      # noqa: BLE001
                problems.append(f"does not parse: {type(error).__name__}: {str(error)[:80]}")
            if sheets:
                if sum(s["rows"] for s in sheets) > MAX_ROWS:
                    problems.append("more rows than the limit")
                if not any(s["rows"] >= 16 and s["columns"] >= 3 for s in sheets):
                    problems.append("no sheet of 15 data rows and 3 columns")
            record = {**record, "sheets": sheets, "sha256": digest, "bytes": len(data), "host": host}
            seen_hashes.add(digest)
            seen_urls.add(record.get("url"))
        shape = "; ".join(f"{s['name'][:18]} {s['rows']}x{s['columns']}" for s in record.get("sheets", [])[:5])
        print(f"{'OK  ' if not problems else 'DROP'} {listing.stem} {record.get('id', '?')[:52]:52s} {record.get('kind', '?'):7s} {host:26s} {len(record.get('sheets', []))} sheets [{shape[:90]}] {'; '.join(problems)}")
        if not problems:
            accepted.append({**record, "sourced_by": listing.stem})
out_path.write_text(json.dumps(accepted, indent=1), encoding="utf-8", newline="\n")
kinds = {}
for record in accepted:
    kinds[(record.get("domain"), record.get("kind"))] = kinds.get((record.get("domain"), record.get("kind")), 0) + 1
print(len(accepted), "accepted", kinds)
