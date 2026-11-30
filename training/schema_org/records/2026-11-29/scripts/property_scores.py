"""One property under one or more heads: where its held and not-held instances score, by source and split, and the
texts on either side of the threshold.

usage (a clean checkout as cwd): <.venv python> -X utf8 property_scores.py PROPERTY CORPUS.jsonl NAME=HEAD [...] -- CACHE.npz [...]"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.getcwd())

import numpy as np  # noqa: E402

from training.schema_org.evaluate import embeddings, load_head  # noqa: E402

split = sys.argv.index("--")
name, corpus = sys.argv[1], Path(sys.argv[2])
heads = dict(spec.split("=", 1) for spec in sys.argv[3:split])
caches = [Path(value) for value in sys.argv[split + 1:]]
uri = "https://schema.org/" + name
rows = []
for line in corpus.open(encoding="utf-8"):
    row = json.loads(line)
    if row["split"] == "train":
        continue
    if uri in row.get("unknown", ()):
        continue
    rows.append(row)
vectors = embeddings([row["text"] for row in rows], caches)
held = np.array([uri in row["properties"] for row in rows])
kind = np.array(["ordinary" if row["source"] == "ordinary_sheets" else row["source"] for row in rows])
part = np.array([row["split"] for row in rows])
for label, folder in heads.items():
    head = load_head(folder)
    column = head["properties"].index(uri)
    scores = 1.0 / (1.0 + np.exp(-(vectors @ head["weight"][column] + head["bias"][column])))
    threshold = head["thresholds"][uri]
    print(f"== {label}: threshold {threshold:.4f}")
    for which in ("validation", "test"):
        for source in sorted(set(kind)):
            chosen = (part == which) & (kind == source)
            positives, negatives = scores[chosen & held], scores[chosen & ~held]
            if not len(positives) and not (negatives >= 0.3).any():
                continue
            quantiles = np.round(np.quantile(positives, [0.1, 0.25, 0.5, 0.75]), 3).tolist() if len(positives) else []
            print(f"  {which:10s} {source:16s} held {len(positives):4d} fired {int((positives >= threshold).sum()):4d} "
                  f"score quantiles 10/25/50/75 {quantiles} | not held {len(negatives):5d} fired "
                  f"{int((negatives >= threshold).sum()):3d}, at .5 or more {int((negatives >= 0.5).sum()):3d}, "
                  f"at .8 or more {int((negatives >= 0.8).sum()):3d}")
    if label == list(heads)[-1]:
        def show(title, chosen, order, count=14):
            indices = np.nonzero(chosen)[0]
            indices = indices[np.argsort(order * scores[indices])][:count]
            print(f"  -- {title}")
            for index in indices:
                text = rows[index]["text"][:150].replace("\n", " / ")
                print(f"     {scores[index]:.3f} {part[index][:4]} {kind[index][:9]:9s} {text}")
        show("not held, highest scores (validation and test)", ~held, -1, 24)
        show("held, ordinary tables, lowest scores", held & (kind == "ordinary"), 1, 20)
        show("held, publishers, lowest scores", held & (kind != "ordinary"), 1, 12)
