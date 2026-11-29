"""The properties a head gives a training table's text some chance of and does not fire: the pairs the fixture has so
far taken as not held without anyone reading them. Every (text, specific property) that any given head scores at
FLOOR or more and that no judge has read is written as real_sheets' fires are (pairs.jsonl, to_judge.jsonl), so the
same judging and the same fixture builder take them.

usage (the clean checkout as cwd): <.venv python> -X utf8 near_misses.py TEXTS.jsonl OUT_DIR FLOOR JUDGMENTS.jsonl NAME=HEAD_FOLDER [...] -- CACHE.npz [...]"""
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

split = sys.argv.index("--")
texts_path, out, floor, judgments = Path(sys.argv[1]), Path(sys.argv[2]), float(sys.argv[3]), Path(sys.argv[4])
heads = dict(spec.split("=", 1) for spec in sys.argv[5:split])
caches = [Path(value) for value in sys.argv[split + 1:]]
contract = load_contract()
generic = generic_evidence(contract)
judged = {json.loads(line)["pair"] for line in judgments.open(encoding="utf-8")}
rows = [json.loads(line) for line in texts_path.open(encoding="utf-8")]
vectors = embeddings([row["text"] for row in rows], caches)
pairs: dict[tuple[int, str], dict] = {}
counts = Counter()
for name, folder in heads.items():
    head = load_head(folder)
    scores = 1.0 / (1.0 + np.exp(-(vectors @ head["weight"].T + head["bias"])))
    for column, uri in enumerate(head["properties"]):
        if uri in generic or uri not in head["qualified"]:
            continue
        for index in np.nonzero(scores[:, column] >= floor)[0]:
            if pair_id(rows[int(index)]["text"], uri) in judged:
                continue
            fired = bool(scores[index, column] >= head["thresholds"][uri])
            pairs.setdefault((int(index), uri), {}).setdefault(name, []).append(None)
            counts[f"{name}: {'fired' if fired else 'not fired'}"] += 1
out.mkdir(parents=True, exist_ok=True)
with (out / "pairs.jsonl").open("w", encoding="utf-8", newline="\n") as full, \
        (out / "to_judge.jsonl").open("w", encoding="utf-8", newline="\n") as blind:
    for (index, uri), by in sorted(pairs.items(), key=lambda item: pair_id(rows[item[0][0]]["text"], item[0][1])):
        row, prop = rows[index], contract.properties[uri]
        pair = pair_id(row["text"], uri)
        full.write(json.dumps({"pair": pair, **{key: row[key] for key in ("set", "book", "table", "column", "kind", "text")},
                               "property": prop.name, "fired_by": by}, ensure_ascii=False) + "\n")
        blind.write(json.dumps({"pair": pair, "text": row["text"], "property": prop.name, "definition": prop.comment},
                               ensure_ascii=False) + "\n")
print(len(pairs), "pairs nobody has read;", dict(counts),
      Counter(contract.properties[uri].name for (_index, uri) in pairs).most_common(12))
