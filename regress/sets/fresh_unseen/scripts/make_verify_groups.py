"""The blind check's inputs: every candidate whose program printed its gold, as a question alone (no sheet, no gold, no
program, no note), in the writers' workbook groups.

  candidates.json + writer_groups/group_K.json  ->  verify_groups/group_K.json
usage: python -X utf8 make_verify_groups.py"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
candidates = [c for c in json.loads((ROOT / "candidates.json").read_text(encoding="utf-8")) if not c["problem"]]
target = ROOT / "verify_groups"
target.mkdir(exist_ok=True)
total = 0
for path in sorted((ROOT / "writer_groups").glob("group_*.json")):
    books = json.loads(path.read_text(encoding="utf-8"))
    rows = []
    for book in books:
        for candidate in candidates:
            if candidate["workbook_id"] == book["id"]:
                rows.append({"candidate_id": candidate["candidate_id"], "workbook": book["file"], "question": candidate["question"],
                             "answer_type": candidate["answer_type"]})
    (target / path.name).write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8", newline="\n")
    total += len(rows)
    print(path.name, len(books), "workbooks", len(rows), "questions")
print("questions to check", total, "of", len(candidates))
