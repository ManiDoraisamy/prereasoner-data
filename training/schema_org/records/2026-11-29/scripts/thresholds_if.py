"""What a head's thresholds would be if its validation labels took the judges' reading of the publisher fires the corpus
calls not held (right: held; undecided: unknown), and what the head then fires on the judged real workbooks.

usage (a clean checkout as cwd): <.venv python> -X utf8 thresholds_if.py CORPUS.jsonl HEAD_FOLDER PUBLISHER_DIR DEV_TEXTS.jsonl JUDGMENTS.jsonl -- CACHE.npz [...]"""
import json
import os
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, os.getcwd())

import numpy as np  # noqa: E402

from engine.schema_org import load_contract  # noqa: E402
from training.schema_org.evaluate import embeddings, load_head  # noqa: E402
from training.schema_org.real_sheets import pair_id  # noqa: E402
from training.schema_org.source_adapters import generic_evidence  # noqa: E402
from training.schema_org.train_property_head import _precision_threshold  # noqa: E402

split = sys.argv.index("--")
corpus, folder, judged_dir, dev_path, judgments = (Path(value) for value in sys.argv[1:6])
caches = [Path(value) for value in sys.argv[split + 1:]]
contract = load_contract()
generic = generic_evidence(contract)
head = load_head(str(folder))

a, b = {}, {}
for path in sorted(judged_dir.glob("judge_a_*.json")):
    a.update(json.loads(path.read_text(encoding="utf-8")))
for path in sorted(judged_dir.glob("judge_b_*.json")):
    b.update(json.loads(path.read_text(encoding="utf-8")))
said = {}
for pair in a:
    va, vb = a[pair]["verdict"], b[pair]["verdict"]
    said[pair] = "right" if va == vb == "right" else "wrong" if va == vb == "wrong" else "undecided"

rows = [row for row in map(json.loads, corpus.open(encoding="utf-8")) if row["split"] == "validation"]
vectors = embeddings([row["text"] for row in rows], caches)
ordinary = np.array([row["source"] == "ordinary_sheets" for row in rows])
dev = [json.loads(line) for line in dev_path.open(encoding="utf-8")]
dev_vectors = embeddings([row["text"] for row in dev], caches)
verdicts = {}
for row in map(json.loads, judgments.open(encoding="utf-8")):
    same = row["judge_a"] == row["judge_b"] and row["judge_a"] in ("right", "wrong")
    verdicts[row["pair"]] = row["judge_a"] if same else "set aside"

moved, totals = [], {"as it is": Counter(), "validation labels as the judges read them": Counter()}
by_property = {}
for column, uri in enumerate(head["properties"]):
    if uri in generic or uri not in head["qualified"]:
        continue
    name = contract.properties[uri].name
    scores = 1.0 / (1.0 + np.exp(-(vectors @ head["weight"][column] + head["bias"][column])))
    known = np.array([uri not in row.get("unknown", ()) for row in rows])
    labels = np.array([uri in row["properties"] for row in rows])
    before, _ = _precision_threshold(scores[known], labels[known], 0.95, apart=ordinary[known])
    fixed_known, fixed_labels, changed = known.copy(), labels.copy(), Counter()
    for index, row in enumerate(rows):
        if labels[index] or not known[index] or ordinary[index]:
            continue
        verdict = said.get(pair_id(row["text"], uri))
        if verdict == "right":
            fixed_labels[index] = True
            changed["held"] += 1
        elif verdict == "undecided":
            fixed_known[index] = False
            changed["unknown"] += 1
    after, _ = _precision_threshold(scores[fixed_known], fixed_labels[fixed_known], 0.95, apart=ordinary[fixed_known])
    dev_scores = 1.0 / (1.0 + np.exp(-(dev_vectors @ head["weight"][column] + head["bias"][column])))
    for label, threshold in (("as it is", head["thresholds"][uri]), ("validation labels as the judges read them", after if changed else head["thresholds"][uri])):
        for index in np.nonzero(dev_scores >= threshold)[0]:
            verdict = verdicts.get(pair_id(dev[int(index)]["text"], uri), "unjudged")
            totals[label][verdict] += 1
            by_property.setdefault(name, {}).setdefault(label, Counter())[verdict] += 1
    if changed:
        moved.append((name, head["thresholds"][uri], before, after, dict(changed)))
print("thresholds (the head's own, recomputed here, with the judges' labels) where a validation label changed:")
for name, own, before, after, changed in sorted(moved, key=lambda item: item[3] - item[2]):
    print(f"  {name:20s} {own:.4f} {before:.4f} -> {after:.4f}  {changed}")
for label, counts in totals.items():
    print(f"{label}: {dict(counts)}")
for name, both in sorted(by_property.items()):
    first, second = both.get("as it is", Counter()), both.get("validation labels as the judges read them", Counter())
    if first != second:
        print(f"  {name:20s} {dict(first)} -> {dict(second)}")
