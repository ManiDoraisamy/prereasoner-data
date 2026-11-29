"""The hand-written probes of tests/test_schema_probes.py, property layer, for every fit of every family: which
must-fire properties fire, which must-not-fire ones do not, and the evidence separations. Embeddings from a cache
(the probe tables' summaries, probe_texts.json), heads from candidate folders.
usage (repository root): python -X utf8 training/schema_org/records/2026-11-29/scripts/probe_scores.py PROBE_TEXTS.json CACHE.npz NAME=FOLDER[,FOLDER...] [...]"""
import json
import os
import sys
from pathlib import Path

texts_path, cache = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
specs = sys.argv[3:]
sys.path.insert(0, os.getcwd())       # run from the repository root

import numpy as np  # noqa: E402

from tests.test_schema_probes import DISCRIMINATION_PROBES, PROPERTY_PROBES  # noqa: E402
from training.schema_org.evaluate import embeddings, load_head  # noqa: E402

texts = json.loads(texts_path.read_text(encoding="utf-8"))
name_of = lambda table: "diagnosis codes, no system" if table["name"] == "diagnosis codes" and "coding system" not in table["columns"] else table["name"]  # noqa: E731
names = list(texts)
vectors = dict(zip(names, embeddings([texts[n] for n in names], [cache])))
uri = lambda prop: f"https://schema.org/{prop}"  # noqa: E731

for spec in specs:
    family, folders = spec.split("=", 1)
    passed = 0
    heads = [load_head(folder) for folder in folders.split(",")]
    for head in heads:
        index = {u: i for i, u in enumerate(head["properties"])}
        score = lambda table_name, prop: float(1 / (1 + np.exp(-(vectors[table_name] @ head["weight"][index[uri(prop)]] + head["bias"][index[uri(prop)]])))) if uri(prop) in index else 0.0  # noqa: E731
        fires = lambda table_name, prop: uri(prop) in head["qualified"] and score(table_name, prop) >= head["thresholds"][uri(prop)]  # noqa: E731
        fails = []
        for table, must, must_not in PROPERTY_PROBES:
            t = name_of(table)
            fails += [f"{t}: {p} must fire ({score(t, p):.3f} against {head['thresholds'].get(uri(p), 0.5):.3f}{'' if uri(p) in head['qualified'] else ', not qualified'})" for p in must if not fires(t, p)]
            fails += [f"{t}: {p} must not fire ({score(t, p):.3f})" for p in must_not if fires(t, p)]
        for prop, has_it, lacks_it, floor in DISCRIMINATION_PROBES:
            gap = score(name_of(has_it), prop) - score(name_of(lacks_it), prop)
            if gap < floor:
                fails.append(f"{prop}: separation {gap:.3f} under {floor}")
        passed += not fails
        bare = score("diagnosis codes, no system", "codeValue")
        print(f"  {family:16s} seed {head['seed']}: {'PASS' if not fails else 'FAIL'}  codeValue on the bare code table {bare:.3f} against {head['thresholds'].get(uri('codeValue'), 0.5):.3f}"
              + ("" if not fails else "  | " + "; ".join(fails)))
    print(f"{family}: {passed} of {len(heads)} fits pass the property probes")
