"""The properties a head fires, or nearly fires, on a publisher's text that the corpus says the text does not hold:
by property and source, with a sample. These are the fires that set every threshold and every precision the corpus
reports; nobody has read them.

usage (a clean checkout as cwd): <.venv python> -X utf8 publisher_fires.py CORPUS.jsonl OUT.jsonl FLOOR HEAD_FOLDER -- CACHE.npz [...]"""
import json
import os
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, os.getcwd())

import numpy as np  # noqa: E402

from engine.schema_org import load_contract  # noqa: E402
from training.schema_org.evaluate import embeddings, load_head  # noqa: E402
from training.schema_org.source_adapters import generic_evidence  # noqa: E402

split = sys.argv.index("--")
corpus, out, floor, folder = Path(sys.argv[1]), Path(sys.argv[2]), float(sys.argv[3]), sys.argv[4]
caches = [Path(value) for value in sys.argv[split + 1:]]
contract = load_contract()
generic = generic_evidence(contract)
rows = []
for line in corpus.open(encoding="utf-8"):
    row = json.loads(line)
    if row["split"] != "train" and row["source"] != "ordinary_sheets":
        rows.append(row)
vectors = embeddings([row["text"] for row in rows], caches)
head = load_head(folder)
scores = 1.0 / (1.0 + np.exp(-(vectors @ head["weight"].T + head["bias"])))
fired, near, by_source, held_fires = Counter(), Counter(), Counter(), Counter()
with out.open("w", encoding="utf-8", newline="\n") as target:
    for column, uri in enumerate(head["properties"]):
        if uri in generic or uri not in head["qualified"]:
            continue
        name = contract.properties[uri].name
        threshold = head["thresholds"][uri]
        for index in np.nonzero(scores[:, column] >= floor)[0]:
            row = rows[int(index)]
            fires = bool(scores[index, column] >= threshold)
            if uri in row["properties"]:
                held_fires[name] += fires
                continue
            if uri in row.get("unknown", ()):
                continue
            (fired if fires else near)[name] += 1
            by_source[(row["source"], "fired" if fires else "near")] += 1
            target.write(json.dumps({"instance": row["instance_id"], "source": row["source"], "split": row["split"],
                                     "property": name, "score": round(float(scores[index, column]), 4), "fired": fires,
                                     "text": row["text"]}, ensure_ascii=False) + "\n")
print(len(rows), "publisher instances of the validation and test splits")
print("fired and not held:", sum(fired.values()), "| nearly fired and not held:", sum(near.values()),
      "| fired and held:", sum(held_fires.values()))
print("by source:", dict(sorted(by_source.items())))
for name in sorted(set(fired) | set(near), key=lambda key: -(fired[key] + near[key]))[:40]:
    print(f"  {name:24s} fired not held {fired[name]:4d}  near {near[name]:4d}  fired held {held_fires[name]:5d}")
