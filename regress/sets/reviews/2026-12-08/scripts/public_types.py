"""Totals only (walled sets: nothing of a question, id, gold or answer is printed).
1. DataBench test by the dataset's own answer type: how many, and each system's right count (booleans are right by chance).
2. HiTab test sample: the gold's kind, and how many of the engine's right answers are right only by the rounding rule."""
import ast
import collections
import gzip
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[5]))     # the repository root
from regress import eval_sets  # noqa: E402  (light: no engine import at module level)

ROOT = pathlib.Path(__file__).resolve().parents[5] / "regress" / "sets" / "public" / "records"


def load(rel):
    out = {}
    with gzip.open(ROOT / rel, "rt", encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                row = json.loads(line)
                out[row["id"]] = row
    return out


# ------------------------------------------------------------------ DataBench test by type
import pandas as pd  # noqa: E402

engine = load("2026-12-05-605293b5/databench-test/prereasoner.jsonl.gz")
neon = load("2026-11-22-benchmark/databench-test/neon.jsonl.gz")
opus = load("2026-11-22-benchmark/databench-test/opus.jsonl.gz")
kinds, truths = {}, {}
for n in eval_sets.DATABENCH_SPLITS["test"]:
    folder = next(eval_sets._databench_root().glob(f"{n:03d}_*"))
    frame = pd.read_parquet(folder / "qa.parquet", columns=["type", "answer"])
    for at, row in enumerate(frame.itertuples(index=False)):
        kinds[f"db/{folder.name}/{at}"] = row.type
        truths[f"db/{folder.name}/{at}"] = row.answer
print("DataBench test: questions", len(kinds), "in the engine's record", len(set(kinds) & set(engine)))
within = {i for i, row in engine.items() if row.get("kind") != "refused"}
print("within the upload limit:", len(within))
table = collections.defaultdict(lambda: collections.Counter())
for i in within:
    kind = kinds.get(i, "?")
    table[kind]["n"] += 1
    table[kind]["engine first"] += bool(engine[i].get("engine"))
    table[kind]["served"] += bool(engine[i].get("served"))
    table[kind]["neon-sql"] += bool(neon.get(i, {}).get("right"))
    table[kind]["opus-sql"] += bool(opus.get(i, {}).get("right"))
    if engine[i].get("kind") == "answered" and not engine[i].get("engine"):
        table[kind]["engine unmarked wrong"] += 1
for kind in sorted(table):
    row = table[kind]
    print(f"  {kind:16s} n {row['n']:3d}  engine first {row['engine first']:3d} ({row['engine first'] / row['n']:.1%})  served {row['served']:3d}"
          f"  neon-sql {row['neon-sql']:3d}  opus-sql {row['opus-sql']:3d}  engine unmarked wrong {row['engine unmarked wrong']}")
booleans = [i for i in within if kinds.get(i) == "boolean"]
gold_true = sum(str(truths[i]).strip().lower() in ("true", "yes", "y") for i in booleans)
print(f"  booleans within the limit: {len(booleans)}; gold true {gold_true}, gold false {len(booleans) - gold_true}")
said = collections.Counter()
for i in booleans:
    answer = engine[i].get("answer") or []
    first = str(answer[0][0]).strip().lower() if answer and answer[0] else "(none)"
    said["true" if first in ("true", "yes", "y", "1") else "false" if first in ("false", "no", "n", "0") else "other"] += 1
print("  engine's first cell on booleans:", dict(said))

# ------------------------------------------------------------------ HiTab test sample
engine = load("2026-12-05-605293b5/hitab-test/prereasoner.jsonl.gz")
golds = {}
with open(eval_sets._hitab_root() / "test_samples.jsonl", encoding="utf-8") as source:
    for row in map(json.loads, source):
        key = f"ht/{row['id']}"
        if key in engine:
            golds[key] = ast.literal_eval(row["answer"]) if isinstance(row["answer"], str) else row["answer"]
print("\nHiTab test sample:", len(engine), "questions; golds found", len(golds))
shape = collections.Counter()
exact = collections.Counter()
for key, gold in golds.items():
    gold = list(gold)
    numbers = [eval_sets._hitab_number(value) for value in gold]
    if len(gold) != 1:
        kind = "several values"
    elif numbers[0] is None:
        kind = "one text"
    else:
        text = str(gold[0])
        kind = "one whole number" if "." not in text else f"one number, {min(len(text.split('.', 1)[1]), 3)}{'+' if len(text.split('.', 1)[1]) > 3 else ''} decimals"
    shape[kind] += 1
    row = engine[key]
    if row.get("engine"):
        exact[(kind, "right")] += 1
        if len(gold) == 1 and numbers[0] is not None:
            answer = row.get("answer") or []
            first = eval_sets._hitab_number(answer[0][0]) if answer and answer[0] else None
            if first is None:
                exact[(kind, "right, first cell no number (record cut?)")] += 1
            elif abs(first - numbers[0]) <= 1e-9 * max(1.0, abs(numbers[0])):
                exact[(kind, "right, equal")] += 1
            else:
                exact[(kind, "right, by rounding only")] += 1
                gap = abs(first - numbers[0])
                exact[(kind, "  rounding gap >= 0.05" if gap >= 0.05 else "  rounding gap < 0.05")] += 1
for kind, count in sorted(shape.items()):
    print(f"  gold {kind:28s} {count:4d}   engine first right {exact[(kind, 'right')]}")
    for (k, label), value in sorted(exact.items()):
        if k == kind and label != "right":
            print(f"       {label}: {value}")
