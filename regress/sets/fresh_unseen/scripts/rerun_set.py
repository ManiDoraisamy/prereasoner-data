"""Run every program of a built set's questions.jsonl again in the sandbox (collect_written.run) and grade what it prints
against its key by the set's grader. usage: python -X utf8 rerun_set.py SET_FOLDER     (prints counts and failures)"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from collect_written import run, fresh_agree  # noqa: E402

folder = Path(sys.argv[1])
rows = [json.loads(line) for line in open(folder / "questions.jsonl", encoding="utf-8")]


def execute(row):
    return run("rerun_" + row["id"], row["program"], folder / row["workbook_file"])


# the programs run six at a time; grading stays on this thread (eval_sets._common loads its module lazily, unlocked)
with ThreadPoolExecutor(max_workers=6) as pool:
    ran = list(pool.map(execute, rows))
results = [(row["id"], error, value, error is None and fresh_agree(row["answer_type"], value, row["gold"]))
           for row, (value, error) in zip(rows, ran)]
failed = [r for r in results if not r[3]]
print("programs", len(results), "print their key", len(results) - len(failed))
for qid, error, value, _ in failed:
    print("  ", qid, error or f"printed {str(value)[:80]}")
