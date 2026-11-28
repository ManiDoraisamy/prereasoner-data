"""Messy dev: each independent reviewer's answer, and each alternative reading it listed, against the key by the set's
own grader (regress.messy_cases.grade).
usage (repository root): python -X utf8 regress/sets/reviews/2026-11-28/scripts/compare_messy.py [--all]"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))     # the repository root
import json

from regress import messy_cases

HERE = Path(__file__).resolve().parents[1] / "messy"
cases = messy_cases.cases()
answers = {}
for path in sorted(HERE.glob("answers_*.json")):
    for row in json.loads(path.read_text(encoding="utf-8")):
        answers[row["id"]] = row


def rows_of(answer):
    """A reviewer's answer as result rows: a table as it is, a listing as that many rows."""
    if isinstance(answer, dict) and "row_count" in answer:
        first = [row if isinstance(row, list) else list(row.values()) if isinstance(row, dict) else [row] for row in answer.get("first") or []]
        count = int(answer["row_count"])
        return (first + [["row"]] * count)[:count]
    if isinstance(answer, list):
        return [row if isinstance(row, list) else list(row.values()) if isinstance(row, dict) else [row] for row in answer]
    return [[answer]]


def graded(expected, answer) -> bool:
    try:
        return messy_cases.grade(expected, {"result": {"columns": [], "rows": rows_of(answer)}})[0] == "right"
    except Exception:      # noqa: BLE001
        return False


def shown(expected):
    kind, gold = expected
    if isinstance(gold, dict):
        gold = {str(k): v for k, v in gold.items()}
    return f"{kind}: {json.dumps(gold, ensure_ascii=False, default=str)[:260]}"


out = []
for at, case in enumerate(cases):
    if case.split != "dev":
        continue
    said = answers.get(f"messy{at}")
    if said is None:
        continue
    main = graded(case.expected, said["answer"])
    alternates = [{"reading": alt.get("reading"), "answer": alt.get("answer"), "right": graded(case.expected, alt.get("answer"))} for alt in said.get("alternatives") or []]
    out.append({"id": f"messy{at}", "workbook": case.workbook, "family": case.family, "question": case.question, "key": shown(case.expected), "reviewer": said["answer"],
                "reading": said.get("reading"), "confidence": said.get("confidence"), "main_right": main, "alternatives": alternates,
                "class": "agree" if main and not alternates else "agree, other readings exist" if main else "key is the reviewer's other reading" if any(a["right"] for a in alternates) else "disagree"})
(HERE / "comparison.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
tally = {}
for r in out:
    tally[r["class"]] = tally.get(r["class"], 0) + 1
print("compared", len(out), tally)
for r in out:
    if r["class"] in ("disagree", "key is the reviewer's other reading") or "--all" in sys.argv and r["alternatives"]:
        print(f"\n--- {r['id']} [{r['workbook']}/{r['family']}] {r['class']} conf={r['confidence']}\n  Q: {r['question']}\n  KEY: {r['key']}\n  REVIEWER: {json.dumps(r['reviewer'], ensure_ascii=False)[:260]}\n  reading: {str(r['reading'])[:300]}")
        for alt in r["alternatives"]:
            print(f"  alt {'(= KEY)' if alt['right'] else '       '}: {str(alt['reading'])[:200]} -> {json.dumps(alt['answer'], ensure_ascii=False)[:160]}")
