"""Where the dev replay's answers are lost, from the committed reference (regress/sets/dev_decisions/reference): per
set, right first answers, a right reading among the candidates listed, the listing's recall at k (the first k
candidates in the order the choice is shown them), the choice's pick against the listing's first candidate, and how
many distinct answers the listed candidates return; fresh dev by round, by the kind its question was written as, and by
what its gold program does (fresh_dev/questions.jsonl holds the pandas program that computed each key).
  python regress/sets/reviews/2026-12-08/scripts/dev_stages.py"""
import collections
import gzip
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[5]
REFERENCE = ROOT / "regress" / "sets" / "dev_decisions" / "reference"
RIGHT = ("right", "flagged_right")
ROUNDS = (("rounds one and two (FD-0001 to FD-0352)", 1, 352), ("round three's find half (FD-0353 to FD-0539)", 353, 539),
          ("round four's find half (FD-0540 to FD-0654)", 540, 654))


def records(name: str) -> list[dict]:
    with gzip.open(REFERENCE / f"{name}.jsonl.gz", "rt", encoding="utf-8") as source:
        return [json.loads(line) for line in source]


def listed(row: dict) -> bool:
    return any(row.get("listed_right") or [])


def pick(row: dict):
    """The answer the choice gives most probability, summed over the listed candidates that return it."""
    mass = collections.defaultdict(float)
    for at, answer in enumerate(row.get("listed_answer") or []):
        mass[answer] += (row.get("choose_p") or {}).get(f"r{at:02d}", 0.0)
    return max(mass.items(), key=lambda held: held[1])[0] if mass else None


def shapes(program: str) -> list[str]:
    """What a gold pandas program does, by its text; a program counts under each."""
    found = []
    if len(set(re.findall(r"sheet_name\s*=\s*['\"]([^'\"]+)", program))) > 1:
        found.append("several tabs")
    for name, pattern in (("groups", r"groupby|value_counts|pivot"),
                          ("across columns", r"axis\s*=\s*1|\.T\b|\.iloc\[\s*\w+\s*,\s*\d+\s*:\s*\d*\]|for\s+\w+\s+in\s+range\(|\.loc\[[^\]]*,\s*\["),
                          ("rank", r"nlargest|nsmallest|sort_values|idxmax|idxmin|argmax|argmin"),
                          ("aggregate", r"\.sum\(|\.mean\(|\.median\(|\.count\(|len\(|\.nunique\(|\.max\(|\.min\(|\.std\("),
                          ("ratio", r"[\w\)\]]\s*/\s*[\w\(]|\*\s*100|pct_change"),
                          ("difference", r"[\w\)\]]\s-\s[\w\(]"),
                          ("label match", r"str\.contains|str\.startswith|str\.strip\(\)\s*==|==\s*['\"]"),
                          ("comparison", r"[<>]=?\s*[\d\w]")):
        if re.search(pattern, program):
            found.append(name)
    return found or ["plain lookup"]


def table(title: str, counts: dict) -> None:
    print(title)
    for name, (n, held, right) in sorted(counts.items(), key=lambda item: -item[1][0]):
        print(f"  {name:20} n {n:4d} | a right reading listed {held:4d} ({100 * held / n:5.1f}%) | right {right:4d} ({100 * right / n:5.1f}%)")


print(f"{'set':10} {'n':>5} {'right':>6} {'listed':>7} {'never':>6} | recall at 1, 3, 5, 10, 20, 50 | {'pick is first':>13} {'distinct':>8} {'slots':>6}")
for name in ("freshdev", "wtq", "databench", "messy"):
    rows = records(name)
    at = [sum(any((row.get("listed_right") or [])[:k]) for row in rows) for k in (1, 3, 5, 10, 20, 50)]
    held = [row for row in rows if row.get("listed_answer")]
    print(f"{name:10} {len(rows):5d} {sum(row['label'] in RIGHT for row in rows):6d} {sum(map(listed, rows)):7d} {len(rows) - sum(map(listed, rows)):6d} | "
          f"{at} | {sum(pick(row) == row['listed_answer'][0] for row in held):13d} "
          f"{sum(len(set(row['listed_answer'])) for row in held) / len(held):8.1f} {sum(len(row['listed_answer']) for row in held) / len(held):6.1f}")

fresh = {row["id"].split("/")[-1]: row for row in records("freshdev")}
questions = {}
with open(ROOT / "regress" / "sets" / "fresh_dev" / "questions.jsonl", encoding="utf-8") as source:
    for line in source:
        question = json.loads(line)
        if question["id"] in fresh:
            questions[question["id"]] = question
print()
for title, first, last in ROUNDS:
    rows = [row for key, row in fresh.items() if first <= int(key[3:]) <= last]
    held = [row for row in rows if listed(row)]
    picked = sum(any(right and answer == pick(row) for right, answer in zip(row["listed_right"], row["listed_answer"])) for row in held)
    print(f"fresh dev, {title}: n {len(rows)} | the pick right {picked} ({100 * picked / len(rows):.1f}%) | a right reading listed {len(held)} "
          f"({100 * len(held) / len(rows):.1f}%) | the pick right given listed {100 * picked / len(held):.1f}% | the listing's first right "
          f"{sum(bool((row.get('listed_right') or [False])[0]) for row in rows)} ({100 * sum(bool((row.get('listed_right') or [False])[0]) for row in rows) / len(rows):.1f}%)")
for title, first, last in (("rounds one and two", 1, 352), ("rounds three and four, find halves", 353, 654)):
    kinds, shaped = collections.defaultdict(lambda: [0, 0, 0]), collections.defaultdict(lambda: [0, 0, 0])
    for key, question in questions.items():
        if first <= int(key[3:]) <= last:
            row = fresh[key]
            for counts, name in ((kinds, question.get("kind") or "?"), *((shaped, shape) for shape in shapes(question.get("program") or ""))):
                counts[name][0] += 1
                counts[name][1] += listed(row)
                counts[name][2] += row["label"] in RIGHT
    print()
    table(f"fresh dev, {title}, by the kind the question was written as", kinds)
    table(f"fresh dev, {title}, by what the gold program does", shaped)
