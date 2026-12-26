"""Read-only audit: fresh dev (FD- ids only) served records against the questions file.
Totals by answer type, yes/no, several-row answers, the alternates, the rounds. Prints no judge-half item."""
import pathlib
import collections
import gzip
import json
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[5]))     # the repository root
from regress import eval_sets  # noqa: E402  (light: stdlib only at import)

ROOT = str(pathlib.Path(__file__).resolve().parents[5])
RUN = sys.argv[1] if len(sys.argv) > 1 else "regress/sets/dev_decisions/served_runs/2026-12-05-land4/freshdev.served.jsonl.gz"

questions = {}
with open(ROOT + "/regress/sets/fresh_dev/questions.jsonl", encoding="utf-8") as source:
    for line in source:
        row = json.loads(line)
        questions["fd/" + row["id"]] = row

with gzip.open(ROOT + "/" + RUN, "rt", encoding="utf-8") as source:
    rows = [json.loads(line) for line in source if line.strip()]
assert all(row["id"].startswith("fd/") for row in rows)


def round_of(key: str) -> str:
    n = int(key.split("-")[1])
    return "1" if n <= 208 else "2" if n <= 352 else "3" if n <= 539 else "4"


print("run", RUN, "questions", len(rows))
by_type = collections.defaultdict(lambda: collections.Counter())
by_round = collections.defaultdict(lambda: collections.Counter())
for row in rows:
    q = questions[row["id"]]
    for group, key in ((by_type, q["answer_type"]), (by_round, round_of(row["id"]))):
        group[key]["n"] += 1
        group[key]["first_right"] += bool(row["first_right"])
        group[key]["final_right"] += bool(row["final_right"])
        group[key]["first_by_key"] += bool(row.get("first_by_key", row["first_right"]))
        group[key]["final_by_key"] += bool(row.get("final_by_key", row["final_right"]))
for name, group in (("answer type", by_type), ("round", by_round)):
    print("by", name)
    for key in sorted(group):
        c = group[key]
        print(f"  {key:8} n {c['n']:4} first right {c['first_right']:4} ({100 * c['first_right'] / c['n']:.1f}%) by key {c['first_by_key']:4} | final right {c['final_right']:4} ({100 * c['final_right'] / c['n']:.1f}%) by key {c['final_by_key']:4}")

# yes/no: the word alone
yn = [row for row in rows if questions[row["id"]]["answer_type"] == "yes_no"]
gold_yes = sum(eval_sets._common().norm_yes_no(questions[row["id"]]["gold"]) == "yes" for row in yn)
answered = [row for row in yn if row["first"] == "answer"]
said = collections.Counter()
for row in answered:
    first = (row.get("first_rows") or [[None]])[0][0] if row.get("first_rows") else None
    said[str(eval_sets._common().norm_yes_no(first))] += 1
print(f"yes/no questions {len(yn)}: gold yes {gold_yes}, gold no {len(yn) - gold_yes}; first answers given {len(answered)}, said {dict(said)}; first right {sum(bool(r['first_right']) for r in yn)}, final right {sum(bool(r['final_right']) for r in yn)}")
levels = collections.Counter((row.get("level"), bool(row["first_right"])) for row in yn)
print("  yes/no by level (level, right):", dict(levels))

# answers of several rows graded right on a single-value question
several = collections.Counter()
last_number = collections.Counter()
to_number = eval_sets._common().to_number
for row in rows:
    q = questions[row["id"]]
    kept = row.get("first_rows") or []
    if row["first"] != "answer":
        continue
    t = q["answer_type"]
    if t != "list":
        several[(t, "right" if row["first_right"] else "wrong", "several rows" if len(kept) > 1 else "one row")] += 1
        if kept and len(kept[0]) > 1:
            several[(t, "right" if row["first_right"] else "wrong", "several cells in row 1")] += 1
    if t == "number" and kept and to_number(kept[0][0]) is None:
        last_number["number asked, first cell no number", "right" if row["first_right"] else "wrong"] += 1
print("single-value questions, first answers by shape:")
for key in sorted(several):
    print("  ", key, several[key])
print("number questions whose first cell is no number (graded on the row's last number):", dict(last_number))

# the marks: unmarked and wrong
marks = collections.Counter((row.get("level"), bool(row["first_right"])) for row in rows if row["first"] == "answer")
print("first answers by mark (level, right):")
for key in sorted(marks, key=str):
    print("  ", key, marks[key])
print("what the person gets first:", dict(collections.Counter(row["first"] for row in rows)), "final:", dict(collections.Counter(row["final"] for row in rows)))
print("retried:", dict(collections.Counter((str(row.get("retried")), bool(row["final_right"])) for row in rows)))

# small whole-number golds (a count that a wrong reading can meet by accident)
small = [row for row in rows if questions[row["id"]]["answer_type"] == "number" and to_number(questions[row["id"]]["gold"]) is not None
         and float(to_number(questions[row["id"]]["gold"])).is_integer() and 0 <= to_number(questions[row["id"]]["gold"]) <= 5]
print(f"number questions with a whole gold from 0 to 5: {len(small)}, first right {sum(bool(r['first_right']) for r in small)}")
