"""The judge half's totals from a read's per-question progress file (regress.run_frozen writes it beside its report; it
holds no question and no answer): first and served right by the form the question was written as, by mark, by what the
person gets, and the seconds a question took. Totals only: no id is printed.
  python judge_totals.py <a read's progress.jsonl>"""
import collections
import json
import statistics
import sys

rows = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
n = len(rows)
print(f"questions {n} | first right {sum(bool(row['first_right']) for row in rows)} | served right {sum(bool(row['final_right']) for row in rows)}"
      f" | retried {sum(bool(row.get('retried')) for row in rows)}")
for title, key in (("by form", "form"), ("by mark", "level"), ("what the person gets first", "first"), ("route", "route")):
    counts = collections.defaultdict(lambda: [0, 0, 0])
    for row in rows:
        held = counts[str(row.get(key))]
        held[0] += 1
        held[1] += bool(row["first_right"])
        held[2] += bool(row["final_right"])
    print(title + ": " + "; ".join(f"{name} {count}: first {first}, served {final}" for name, (count, first, final) in sorted(counts.items(), key=lambda item: -item[1][0])))
wrong = [row for row in rows if not row["first_right"]]
by_form = collections.Counter(str(row.get("form")) for row in wrong)
print(f"first answers wrong {len(wrong)}: " + ", ".join(f"{name} {count}" for name, count in by_form.most_common()))
unmarked = sum(row.get("first") == "answer" and row.get("level") in ("likely_correct", "very_likely_correct") and not row["first_right"] for row in rows)
print(f"unmarked and wrong {unmarked}")
seconds = [row["seconds"] for row in rows if isinstance(row.get("seconds"), (int, float))]
if seconds:
    print(f"seconds a question: median {statistics.median(seconds):.1f}, mean {statistics.mean(seconds):.1f}, over 60 s: {sum(s > 60 for s in seconds)}")
