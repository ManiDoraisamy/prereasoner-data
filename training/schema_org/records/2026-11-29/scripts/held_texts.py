"""The real-workbook texts of the workbooks exact_fit_real.py holds out (the same hash of set and workbook).
usage: python -X utf8 training/schema_org/records/2026-11-29/scripts/held_texts.py REAL_TEXTS.jsonl OUT.jsonl"""
import hashlib
import json
import sys

bucket = lambda *parts: int(hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:8], 16) % 100  # noqa: E731
kept = 0
with open(sys.argv[2], "w", encoding="utf-8", newline="\n") as out:
    for line in open(sys.argv[1], encoding="utf-8"):
        row = json.loads(line)
        if bucket("teach", row["set"], row["book"]) >= 50:
            out.write(line)
            kept += 1
print("held-out real texts", kept)
