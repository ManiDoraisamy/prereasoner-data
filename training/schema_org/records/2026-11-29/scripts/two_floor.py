"""What a threshold certified on ordinary tables too would do, with no refit: a fitted head's thresholds recomputed
so that each holds the precision floor on the validation instances of ordinary tables as well as on all of them, then
scored on the corpus's test split and on the judged real-workbook fires (a higher threshold only removes fires, so
every fire left is already judged).

usage (the clean checkout as cwd): <.venv python> -X utf8 two_floor.py CORPUS.jsonl HEAD_FOLDER REAL_TEXTS.jsonl JUDGMENTS.jsonl CACHE.npz [CACHE.npz ...]"""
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
from training.schema_org.train_property_head import (  # noqa: E402
    MIN_PROPERTY_PRECISION,
    MIN_PROPERTY_RECALL,
    _metrics,
    load_training_set,
)

corpus, folder, real_texts, judgments = sys.argv[1:5]
caches = [Path(value) for value in sys.argv[5:]]
contract = load_contract()
generic = generic_evidence(contract)
held = load_training_set(corpus, contract)
instances, labels, known, split, index = held["instances"], held["labels"], held["known"], held["split_index"], held["prop_index"]
head = load_head(folder)
assert tuple(head["properties"]) == tuple(held["properties"])
sigmoid = lambda x: 1.0 / (1.0 + np.exp(-x))  # noqa: E731
scores = sigmoid(embeddings([item.text for item in instances], caches) @ head["weight"].T + head["bias"])
ordinary = np.array([item.source == "ordinary_sheets" for item in instances])
rows = [json.loads(line) for line in open(real_texts, encoding="utf-8")]
real = sigmoid(embeddings([row["text"] for row in rows], caches) @ head["weight"].T + head["bias"])
verdicts = {}
for row in map(json.loads, open(judgments, encoding="utf-8")):
    same = row["judge_a"] == row["judge_b"] and row["judge_a"] in ("right", "wrong")
    verdicts[row["pair"]] = row["judge_a"] if same else "set aside"


def threshold_of(uri: str, floors) -> tuple[float, bool]:
    """The highest-recall validation threshold at which every population in ``floors`` (name -> (rows, floor)) holds
    its precision floor; a population no instance of which fires holds it. Placed mid-way to the next score below."""
    column = index[uri]
    val = split["validation"][known[split["validation"], column]]
    s, y = scores[val, column], labels[val, column].astype(bool)
    positives = int(y.sum())
    if not positives:
        return 1.0, False
    best = None
    distinct = np.unique(s)[::-1]
    for place, value in enumerate(distinct):
        fired = s >= value
        ok = True
        for rows_of, floor in floors.values():
            mask = fired & rows_of[val]
            if mask.any() and (y & mask).sum() / mask.sum() < floor:
                ok = False
                break
        if ok:
            recall = (fired & y).sum() / positives
            lower = float(distinct[place + 1]) if place + 1 < len(distinct) else 0.0
            if best is None or recall > best[0]:
                best = (recall, float(value), lower)
    if best is None:
        return float(np.nextafter(float(s.max()), np.inf)), False
    return (best[1] + best[2]) / 2.0, True


def read(name: str, floors) -> None:
    thresholds, qualified = {}, []
    for uri in held["properties"]:
        threshold, feasible = threshold_of(uri, floors)
        column = index[uri]
        val = split["validation"][known[split["validation"], column]]
        metrics = _metrics(scores[val, column], labels[val, column], threshold)
        thresholds[uri] = threshold
        if feasible and metrics["precision"] >= MIN_PROPERTY_PRECISION and metrics["recall"] >= MIN_PROPERTY_RECALL:
            qualified.append(uri)
    out = {"qualified": len(qualified)}
    for view, mask, part in (("test all", np.ones(len(instances), bool), "test"), ("test ordinary", ordinary, "test"),
                             ("test other", ~ordinary, "test"), ("validation ordinary", ordinary, "validation"),
                             ("train ordinary", ordinary, "train")):
        tp = fp = fn = 0
        for uri in qualified:
            if uri in generic:
                continue
            column = index[uri]
            test = split[part][known[split[part], column] & mask[split[part]]]
            fired, truth = scores[test, column] >= thresholds[uri], labels[test, column].astype(bool)
            tp += int((fired & truth).sum()); fp += int((fired & ~truth).sum()); fn += int((~fired & truth).sum())
        out[view] = f"{tp / max(tp + fn, 1):.4f}/{tp / max(tp + fp, 1):.4f} (tp {tp} fp {fp} fn {fn})"
    counts, by_set = Counter(), Counter()
    for uri in qualified:
        if uri in generic:
            continue
        for row_index in np.nonzero(real[:, index[uri]] >= thresholds[uri])[0]:
            said = verdicts.get(pair_id(rows[int(row_index)]["text"], uri), "unjudged")
            counts[said] += 1
            by_set[(rows[int(row_index)]["set"], said)] += 1
    judged = counts["right"] + counts["wrong"]
    out["real"] = f"right {counts['right']} wrong {counts['wrong']} unjudged {counts['unjudged']} precision {counts['right'] / max(judged, 1):.3f}"
    out["by set"] = " ".join(f"{name} {by_set[(name, 'right')]}/{by_set[(name, 'wrong')]}" for name in ("wtq", "freshdev", "demo", "messy", "databench"))
    short = lambda uris: sorted(uri.rsplit("/", 1)[-1] for uri in uris)  # noqa: E731
    out["lost"] = short(set(head["qualified"]) - set(qualified))
    print(name, json.dumps(out), flush=True)
    return thresholds, qualified


everything = np.ones(len(instances), bool)
read("as fitted (one floor, .95 on all)", {"all": (everything, 0.95)})
for floor in (0.95,):
    read(f"ordinary tables hold {floor}", {"all": (everything, 0.95), "ordinary": (ordinary, floor)})
