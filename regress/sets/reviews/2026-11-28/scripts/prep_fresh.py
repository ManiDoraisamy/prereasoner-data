"""Reviewer inputs for fresh dev: the 176 used questions without their golds or programs, in groups of workbooks.
The questions as a reviewer gets them, written to a folder outside the repository.
usage (repository root): python -X utf8 regress/sets/reviews/2026-11-28/scripts/prep_fresh.py GROUPS OUT_DIR"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3] / "fresh_dev"
OUT = Path(sys.argv[2]) / "fresh"
OUT.mkdir(parents=True, exist_ok=True)
groups = int(sys.argv[1])
left_out = {Path(name).name for name in json.loads((ROOT / "work" / "same_publication_as_frozen.json").read_text(encoding="utf-8"))["files"]}
rows = [json.loads(line) for line in (ROOT / "questions.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
used = [row for row in rows if Path(row["workbook_file"]).name not in left_out]
books: dict[str, list[dict]] = {}
for row in used:
    books.setdefault(row["workbook_file"], []).append(row)
# balance by file size, largest first, so no reviewer gets every large workbook
order = sorted(books, key=lambda name: -(ROOT / name).stat().st_size)
held: list[list[str]] = [[] for _ in range(groups)]
for at, name in enumerate(order):
    held[at % groups].append(name)
for k, names in enumerate(held):
    items = [{"id": f"fd/{row['id']}", "workbook": str((ROOT / name).resolve()), "sheet": row.get("sheet"), "question": row["question"], "answer_type": row["answer_type"]}
             for name in names for row in books[name]]
    (OUT / f"group_{k}.json").write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    print(f"group {k}: {len(names)} workbooks, {len(items)} questions, {sum((ROOT / n).stat().st_size for n in names) // 1024} KB")
print("questions", len(used), "workbooks", len(books), "answer types", sorted({row["answer_type"] for row in used}))
