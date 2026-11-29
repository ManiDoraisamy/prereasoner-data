"""What the head reads on the tables of BIRD's TRAINING databases: each table's first rows as a client would upload
them (a CSV of the header and up to ROWS rows, read by engine.tables.csv_table as an uploaded sheet is), then the
table's summary and each column the served column path types (training.schema_org.real_sheets.table_texts).
A text one of the development workbooks or another training table also yields is left out.

usage: <python with the evaluation's dependencies> -X utf8 bird_texts.py OUT.jsonl SEEN_TEXTS.jsonl [SEEN_TEXTS.jsonl ...]"""
import glob
import json
import os
import sqlite3
import sys
from collections import Counter
from pathlib import Path

MAIN = Path("C:/work/prereasoner-data")
CLEAN = Path("C:/work/prereasoner-scratch/worktrees/schema-tooling")
out = Path(sys.argv[1]).resolve()
seen_files = [Path(value).resolve() for value in sys.argv[2:]]
for line in (MAIN / ".env").read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
os.environ["PREREASONER_DATA_DIR"] = str(MAIN / "engine" / "data")
os.chdir(CLEAN)
sys.path.insert(0, str(CLEAN))

from engine.tables import canonical_table_name, csv_table, normalize_tables  # noqa: E402
from regress import eval_sets  # noqa: E402
from regress.run_dev_decisions import csv_text  # noqa: E402
from training.schema_org.real_sheets import table_texts  # noqa: E402

ROWS = 500
held = set()
for path in seen_files:
    held.update(json.loads(line)["text"] for line in path.open(encoding="utf-8") if line.strip())
root = eval_sets.datasets() / "bird" / "extracted" / "train" / "train_databases"
counts = Counter()
with out.open("w", encoding="utf-8", newline="\n") as target:
    for path in sorted(glob.glob(str(root / "*" / "*.sqlite"))):
        book = Path(path).parent.name
        connection = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
        connection.text_factory = lambda value: value.decode("utf-8", errors="replace")
        names = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for position, name in enumerate(names):
            cursor = connection.execute('SELECT * FROM "' + name.replace('"', '""') + f'" LIMIT {ROWS}')  # nosec B608
            header = [column[0] for column in cursor.description]
            rows = cursor.fetchall()
            if len(rows) < 3:
                counts["tables of fewer than three rows"] += 1
                continue
            request = normalize_tables([csv_table(csv_text([header, *rows]), canonical_table_name(name, position))])
            counts["tables"] += 1
            for table in request:
                for column, kind, text in table_texts(table):
                    if text in held:
                        counts["texts another set yields"] += 1
                        continue
                    held.add(text)
                    counts[kind] += 1
                    target.write(json.dumps({"set": "bird-train", "book": book, "table": name, "column": column, "kind": kind,
                                             "text": text}, ensure_ascii=False) + "\n")
        connection.close()
print(dict(counts))
