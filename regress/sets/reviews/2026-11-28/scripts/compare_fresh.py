"""Fresh dev: each independent reviewer's answer against the key, by the set's own grader (regress.eval_sets.fresh_agree).
usage (repository root): python -X utf8 regress/sets/reviews/2026-11-28/scripts/compare_fresh.py [--all]"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))     # the repository root
import json

from regress import eval_sets

ROOT = Path("regress/sets/fresh_dev")
HERE = Path(__file__).resolve().parents[1] / "fresh"
left_out = {Path(n).name for n in json.loads((ROOT / "work" / "same_publication_as_frozen.json").read_text(encoding="utf-8"))["files"]}
key = {f"fd/{row['id']}": row for row in map(json.loads, (ROOT / "questions.jsonl").read_text(encoding="utf-8").splitlines())
       if Path(row["workbook_file"]).name not in left_out}
answers = {}
for path in sorted(HERE.glob("answers_*.json")):
    for row in json.loads(path.read_text(encoding="utf-8")):
        answers[row["id"]] = {**row, "group": path.stem[-1]}
print("key", len(key), "answered", len(answers), "missing", sorted(set(key) - set(answers))[:10])
agree = disagree = 0
out = []
for qid in sorted(answers):
    row, said = key[qid], answers[qid]
    same = eval_sets.fresh_agree(row["answer_type"], said["answer"], row["gold"])
    agree += same
    disagree += not same
    out.append({"id": qid, "agree": same, "answer_type": row["answer_type"], "kind": row["kind"], "gold": row["gold"], "reviewer": said["answer"],
                "confidence": said.get("confidence"), "ambiguity": said.get("ambiguity"), "how": said.get("how"), "question": row["question"],
                "workbook": row["workbook_file"], "sheet": row.get("sheet"), "group": said["group"]})
(HERE / "comparison.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
print("agree", agree, "disagree", disagree, "flagged ambiguous", sum(bool(r["ambiguity"]) for r in out))
for r in out:
    if not r["agree"] or (r["ambiguity"] and "--all" in sys.argv):
        print(f"\n--- {r['id']} [{r['answer_type']}/{r['kind']}] group {r['group']} agree={r['agree']} conf={r['confidence']}\n  Q: {r['question']}\n  book: {r['workbook']} | sheet: {r['sheet']}"
              f"\n  KEY: {json.dumps(r['gold'], ensure_ascii=False)[:400]}\n  REVIEWER: {json.dumps(r['reviewer'], ensure_ascii=False)[:400]}\n  how: {r['how']}\n  ambiguity: {r['ambiguity']}")
