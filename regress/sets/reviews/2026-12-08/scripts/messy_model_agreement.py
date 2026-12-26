"""Read-only audit: messy dev (the dev split only): where two models alone give the same first row and the key (with the
review's accepted forms) calls both wrong; and what the accepted forms add for each system. Uses regress.messy_cases (no
engine import) and the committed records."""
import pathlib
import collections
import gzip
import json
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[5]))     # the repository root
from regress.messy_cases import cases, grade_case, number  # noqa: E402

ROOT = str(pathlib.Path(__file__).resolve().parents[5])
RECORDS = ROOT + "/regress/sets/public/records"
SYSTEMS = {"neon-sql": ("2026-11-29-alone", "neon"), "opus-sql": ("2026-11-29-alone", "opus"), "haiku-sql": ("2026-11-30-haiku", "haiku"),
           "sonnet-sql": ("2026-11-30-sonnet", "sonnet")}

every = cases()
dev = {f"messy{at}": case for at, case in enumerate(every) if case.split == "dev"}
print("messy cases:", len(every), "dev:", len(dev), "| with accepted forms beside the key:", sum(bool(c.also) and not c.instead for c in dev.values()),
      "| key replaced:", sum(c.instead for c in dev.values()))
print("dev by expected kind:", dict(collections.Counter(c.expected[0] for c in dev.values())))
print("dev by family:", dict(collections.Counter(c.family for c in dev.values())))
print("dev by workbook:", dict(collections.Counter(c.workbook for c in dev.values())))
several_golds = sum(1 for c in dev.values() if c.expected[0] == "scalar" and isinstance(c.expected[1], (list, tuple)) and len(set(c.expected[1])) > 1)
print("dev scalar keys that take more than one number:", several_golds)

held = {}
for label, (run, name) in SYSTEMS.items():
    with gzip.open(f"{RECORDS}/{run}/messy/{name}.jsonl.gz", "rt", encoding="utf-8") as source:
        rows = {row["id"]: row for row in map(json.loads, filter(str.strip, source))}
    assert all(key in dev for key in rows), "a record outside the dev split"
    held[label] = rows
    by_key = sum(grade_case(dev[k], {"result": {"rows": r.get("answer") or []}}, key_alone=True)[0] == "right" for k, r in rows.items() if r.get("outcome") in ("right", "wrong"))
    print(f"{label:11} {len(rows):3} read, right {sum(bool(r.get('right')) for r in rows.values()):3} (recorded, by the key or the accepted forms); outcomes {dict(collections.Counter(r.get('outcome') for r in rows.values()))}; "
          f"regraded on the kept first rows by the key alone: {by_key}")


def first_row_key(row):
    rows = row.get("answer") or []
    if not rows:
        return None
    numbers = tuple(sorted(round(number(v), 4) for v in rows[0] if number(v) is not None))
    labels = tuple(sorted(str(v).strip().lower() for v in rows[0] if number(v) is None and str(v) not in ("None", "")))
    return (labels, numbers)


suspects = []
nobody = []
for key, case in dev.items():
    wrong = {}
    answered = right = 0
    for label, rows in held.items():
        row = rows.get(key)
        if row is None:
            continue
        answered += 1
        right += bool(row.get("right"))
        if row.get("outcome") == "wrong":
            wrong[label] = first_row_key(row)
    if answered >= 2 and right == 0:
        nobody.append(key)
    groups = collections.defaultdict(list)
    for label, value in wrong.items():
        if value is not None:
            groups[value].append(label)
    best = max(groups.values(), key=len, default=[])
    if len(best) >= 2:
        suspects.append((key, case, best, held[best[0]][key].get("answer")))

print()
print("dev questions where two or more models alone give the same first row and are graded wrong:", len(suspects))
for key, case, best, answer in suspects[:15]:
    print(f"{key} [{case.workbook}/{case.family}] {', '.join(best)}")
    print("   Q:", case.question)
    print("   key:", str(case.expected)[:200], "| accepted beside it:", str(case.also)[:200], "| replaces the key:", case.instead)
    print("   the models' first rows:", str(answer)[:200])
print()
print("dev questions no model alone got right (two or more read it):", len(nobody))
for key in nobody:
    case = dev[key]
    print(f"   {key} [{case.workbook}] {case.question} | key {str(case.expected)[:100]} | {dict((s, held[s][key].get('outcome')) for s in held if key in held[s])}")
