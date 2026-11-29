"""How a property's threshold should answer to the ordinary tables, read with no refit: a fitted head's validation
scores under several rules, each scored on the corpus's test split, on its ordinary tables, and on the judged
real-workbook fires. Needs embeddings of the validation and test instances only (no training rows).

Rules, all keeping the floor of .95 on the whole validation set and the recall floor of .60:
  one floor      nothing more (the trainer before 2026-11-29)
  two floors     the ordinary tables' fires must hold .95 on their own (the trainer since)
  weighed N      one floor in which an ordinary table's fire counts N times (N as in the loss)
  by chance A    two floors, the ordinary tables' refused only when their wrong fires are more than a property at
                 the floor would show by chance (one-sided binomial, level A)

usage (the clean checkout as cwd): <.venv python> -X utf8 floor_rules.py CORPUS.jsonl HEAD_FOLDER REAL_TEXTS.jsonl JUDGMENTS.jsonl CACHE.npz [CACHE.npz ...]"""
import json
import math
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
from training.schema_org.train_property_head import MIN_PROPERTY_PRECISION, MIN_PROPERTY_RECALL, load_training_set  # noqa: E402

corpus, folder, real_texts, judgments = sys.argv[1:5]
caches = [Path(value) for value in sys.argv[5:]]
contract = load_contract()
generic = generic_evidence(contract)
held = load_training_set(corpus, contract)
instances, labels, known, split, index = held["instances"], held["labels"], held["known"], held["split_index"], held["prop_index"]
ordinary = held["ordinary"]
head = load_head(folder)
assert tuple(head["properties"]) == tuple(held["properties"])
sigmoid = lambda x: 1.0 / (1.0 + np.exp(-x))  # noqa: E731
scores = np.zeros(labels.shape, dtype=np.float32)
for part in ("validation", "test"):
    rows_of = split[part]
    scores[rows_of] = sigmoid(embeddings([instances[int(i)].text for i in rows_of], caches) @ head["weight"].T + head["bias"])
rows = [json.loads(line) for line in open(real_texts, encoding="utf-8")]
real = sigmoid(embeddings([row["text"] for row in rows], caches) @ head["weight"].T + head["bias"])
verdicts = {}
for row in map(json.loads, open(judgments, encoding="utf-8")):
    same = row["judge_a"] == row["judge_b"] and row["judge_a"] in ("right", "wrong")
    verdicts[row["pair"]] = row["judge_a"] if same else "set aside"


def chance(wrong: int, fires: int, floor: float) -> float:
    """P(at least ``wrong`` wrong among ``fires``) for a property exactly at the floor."""
    rate = 1.0 - floor
    return sum(math.comb(fires, k) * rate ** k * (1 - rate) ** (fires - k) for k in range(wrong, fires + 1))


def threshold_of(uri: str, rule) -> tuple[float, bool]:
    column = index[uri]
    val = split["validation"][known[split["validation"], column]]
    s, y, o = scores[val, column], labels[val, column].astype(bool), ordinary[val]
    positives = int(y.sum())
    if not positives:
        return 1.0, False
    best = None
    distinct = np.unique(s)[::-1]
    for place, value in enumerate(distinct):
        fired = s >= value
        if rule(int((fired & y & ~o).sum()), int((fired & ~y & ~o).sum()), int((fired & y & o).sum()), int((fired & ~y & o).sum())):
            recall = (fired & y).sum() / positives
            lower = float(distinct[place + 1]) if place + 1 < len(distinct) else 0.0
            if best is None or recall > best[0]:
                best = (recall, float(value), lower)
    if best is None:
        return float(np.nextafter(float(s.max()), np.inf)), False
    return (best[1] + best[2]) / 2.0, True


def read(name: str, rule) -> None:
    thresholds, qualified = {}, []
    for uri in held["properties"]:
        threshold, feasible = threshold_of(uri, rule)
        column = index[uri]
        val = split["validation"][known[split["validation"], column]]
        fired, truth = scores[val, column] >= threshold, labels[val, column].astype(bool)
        tp, fp, fn = int((fired & truth).sum()), int((fired & ~truth).sum()), int((~fired & truth).sum())
        thresholds[uri] = threshold
        if feasible and tp / max(tp + fp, 1) >= MIN_PROPERTY_PRECISION and tp / max(tp + fn, 1) >= MIN_PROPERTY_RECALL:
            qualified.append(uri)
    out = {"qualified": len(qualified)}
    for view, mask in (("test, publishers and Wikidata", ~ordinary), ("test, ordinary tables", ordinary)):
        tp = fp = fn = 0
        for uri in qualified:
            if uri in generic and view.endswith("tables"):
                continue
            column = index[uri]
            test = split["test"][known[split["test"], column] & mask[split["test"]]]
            fired, truth = scores[test, column] >= thresholds[uri], labels[test, column].astype(bool)
            tp += int((fired & truth).sum()); fp += int((fired & ~truth).sum()); fn += int((~fired & truth).sum())
        out[view] = f"{tp / max(tp + fn, 1):.3f}/{tp / max(tp + fp, 1):.3f}" + (f" ({tp} right {fp} wrong {fn} missed)" if view.endswith("tables") else "")
    counts, by_set = Counter(), Counter()
    for uri in qualified:
        if uri in generic:
            continue
        for row_index in np.nonzero(real[:, index[uri]] >= thresholds[uri])[0]:
            said = verdicts.get(pair_id(rows[int(row_index)]["text"], uri), "unjudged")
            counts[said] += 1
            by_set[(rows[int(row_index)]["set"], said)] += 1
    if os.environ.get("LIST") == name:
        for uri in qualified:
            if uri in generic:
                continue
            for row_index in np.nonzero(real[:, index[uri]] >= thresholds[uri])[0]:
                row = rows[int(row_index)]
                said = verdicts.get(pair_id(row["text"], uri), "unjudged")
                if said != "right":
                    print(f"   {said:9s} {row['set']:9s} {row['kind']:6s} {uri.rsplit('/', 1)[-1]:18s} {real[row_index, index[uri]]:.2f}/{thresholds[uri]:.2f} {row['text'][:150]!r}")
    judged = counts["right"] + counts["wrong"]
    out["real workbooks"] = f"right {counts['right']} wrong {counts['wrong']} unjudged {counts['unjudged']} precision {counts['right'] / max(judged, 1):.3f}"
    out["by set"] = " ".join(f"{name} {by_set[(name, 'right')]}/{by_set[(name, 'wrong')]}" for name in ("wtq", "freshdev", "demo", "messy", "databench"))
    short = lambda uris: sorted(uri.rsplit("/", 1)[-1] for uri in uris)  # noqa: E731
    out["not qualified, of the head's own"] = short(set(head["qualified"]) - set(qualified))
    out["qualified beyond the head's own"] = short(set(qualified) - set(head["qualified"]))
    print(f"{name:14s}", json.dumps(out), flush=True)


FLOOR = MIN_PROPERTY_PRECISION
whole = lambda tp, fp, to, fo: (tp + to) / max(tp + fp + to + fo, 1) >= FLOOR  # noqa: E731
read("one floor", whole)
read("two floors", lambda tp, fp, to, fo: whole(tp, fp, to, fo) and (to + fo == 0 or to / (to + fo) >= FLOOR))
for weight in (4, 8, 16):
    read(f"weighed {weight}", lambda tp, fp, to, fo, w=weight: (tp + w * to) / max(tp + fp + w * (to + fo), 1) >= FLOOR)
for level in (0.05, 0.2, 0.5):
    read(f"by chance {level}", lambda tp, fp, to, fo, a=level: whole(tp, fp, to, fo) and (fo == 0 or chance(fo, to + fo, FLOOR) >= a))
