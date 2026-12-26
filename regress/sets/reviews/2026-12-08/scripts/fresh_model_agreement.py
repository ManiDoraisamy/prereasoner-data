"""Read-only audit: on fresh dev (FD- ids: rounds one and two, the find halves) where do two models answering alone
give the same answer and the key calls both wrong? Uses the committed records under regress/sets/public/records.
Prints fresh dev items only (readable per question)."""
import pathlib
import collections
import gzip
import json
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[5]))     # the repository root
from regress import eval_sets  # noqa: E402

ROOT = str(pathlib.Path(__file__).resolve().parents[5])
RECORDS = ROOT + "/regress/sets/public/records"
SYSTEMS = {  # label -> (run, file); the query writers keep 3 rows x 4 cells, the readers 20 values
    "neon-sql": ("2026-11-30-r3", "neon"),
    "opus-sql": ("2026-11-29-alone", "opus"),
    "opus-answer": ("2026-11-30-answer", "opus-answer"),
    "neon-answer": ("2026-11-30-answer", "neon-answer"),
    "sonnet-sql": ("2026-11-30-sonnet", "sonnet"),
    "sonnet-answer": ("2026-11-30-sonnet", "sonnet-answer"),
    "haiku-sql": ("2026-11-30-haiku", "haiku"),
    "haiku-answer": ("2026-11-30-haiku", "haiku-answer"),
}
FAMILY = {"neon-sql": "gemini", "neon-answer": "gemini", "opus-sql": "opus", "opus-answer": "opus", "sonnet-sql": "sonnet",
          "sonnet-answer": "sonnet", "haiku-sql": "haiku", "haiku-answer": "haiku"}

questions = {}
with open(ROOT + "/regress/sets/fresh_dev/questions.jsonl", encoding="utf-8") as source:
    for line in source:
        row = json.loads(line)
        questions["fd/" + row["id"]] = row
accepted = json.load(open(ROOT + "/regress/sets/fresh_dev/accepted.json", encoding="utf-8"))["also_accept"]

held = {}
for label, (run, name) in SYSTEMS.items():
    with gzip.open(f"{RECORDS}/{run}/freshdev/{name}.jsonl.gz", "rt", encoding="utf-8") as source:
        rows = {row["id"]: row for row in map(json.loads, filter(str.strip, source))}
    assert all(key.startswith("fd/") for key in rows)
    held[label] = rows
    print(f"{label:14} {len(rows):4} read, right {sum(bool(r.get('right')) for r in rows.values()):4}, outcomes {dict(collections.Counter(r.get('outcome') for r in rows.values()))}")


def answer_of(row, answer_type):
    rows = row.get("answer") or []
    rows = [list(r) if isinstance(r, (list, tuple)) else [r] for r in rows]     # a reader's older record keeps a flat list of values
    try:
        return eval_sets.fresh_answer(rows, answer_type)
    except Exception:
        return None


def agree(answer_type, a, b) -> bool:
    try:
        return bool(eval_sets.fresh_agree(answer_type, a, b)) or bool(eval_sets.fresh_agree(answer_type, b, a))
    except Exception:
        return False


def round_of(key: str) -> str:
    n = int(key.split("-")[1])
    return "1" if n <= 208 else "2" if n <= 352 else "3" if n <= 539 else "4"


# per question: the systems that answered (a value) and are wrong by the key and the accepted answers
suspects = []
all_wrong = collections.Counter()
for key, q in sorted(questions.items()):
    t = q["answer_type"]
    wrong = {}
    answered = 0
    right = 0
    for label, rows in held.items():
        row = rows.get(key)
        if row is None:
            continue
        if row.get("outcome") in ("right", "wrong"):
            answered += 1
            right += bool(row.get("right"))
            if not row.get("right"):
                value = answer_of(row, t)
                if value is not None:
                    wrong[label] = value
    if answered == 0:
        continue
    if answered >= 2 and right == 0:
        all_wrong[round_of(key)] += 1
    labels = sorted(wrong)
    groups = []     # clusters of systems whose wrong answers agree with each other
    for label in labels:
        for group in groups:
            if agree(t, wrong[label], wrong[group[0]]):
                group.append(label)
                break
        else:
            groups.append([label])
    best = max(groups, key=lambda g: (len({FAMILY[x] for x in g}), len(g)), default=[])
    families = {FAMILY[x] for x in best}
    if len(families) >= 2:
        suspects.append((key, q, best, wrong[best[0]], answered, right))

print()
print(f"fresh dev questions with records: {sum(1 for k in questions if any(k in rows for rows in held.values()))}")
print("questions where two or more model families give one answer the key (and its accepted answers) calls wrong:", len(suspects))
print("  by round:", dict(collections.Counter(round_of(k) for k, *_ in suspects)))
print("  with a frontier pair (gemini + opus) among them:", sum(1 for _k, _q, best, *_ in suspects if {"gemini", "opus"} <= {FAMILY[x] for x in best}))
print("questions every answering system (two or more) got wrong, by round:", dict(all_wrong))
print()
order = sorted(suspects, key=lambda s: (-len({FAMILY[x] for x in s[2]}), -len(s[2]), s[0]))
for key, q, best, value, answered, right in order[:40]:
    print(f"{key} [{q['answer_type']}/{q['kind']}] round {round_of(key)}; {len(best)} systems of {answered} answering agree ({', '.join(best)}); right by key: {right}")
    print("   Q:", q["question"][:230])
    print("   key:", str(q["gold"])[:160], "| accepted beside it:", str(accepted.get(q["id"], {}).get("answers", ""))[:120])
    print("   the models' answer:", str(value)[:160])
