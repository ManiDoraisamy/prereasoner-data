"""Recompute the third and fourth rounds' splits from the two source lists and compare each with its record
(work/split.json, work/fourth_round_split.json): a round's sources of both halves sorted by the sha256 hex of their id,
even positions the find half (that round of regress/sets/fresh_dev), odd positions this set, after the recorded swaps
of adjacent pairs.
Usage: python -I scripts/check_split.py   (prints counts only)"""
import hashlib
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from common import ROOT  # noqa: E402
from sources import fourth_round, records, third_round  # noqa: E402


def dev_round(name):
    path = os.path.join(os.path.dirname(ROOT), "fresh_dev", "scripts", "sources.py")
    spec = importlib.util.spec_from_file_location("fresh_dev_sources", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return [r["id"] for r in module.records() if getattr(module, name)(r["id"])]


def check(find, judge, record_file):
    record = json.load(open(os.path.join(ROOT, "work", record_file), encoding="utf-8"))
    order = sorted(find + judge, key=lambda i: hashlib.sha256(i.encode()).hexdigest())
    half = {i: ("find" if at % 2 == 0 else "judge") for at, i in enumerate(order)}
    for a, b in record["swaps"]:
        half[order[a]], half[order[b]] = half[order[b]], half[order[a]]
    ok = (not set(find) & set(judge) and all(half[i] == "find" for i in find) and all(half[i] == "judge" for i in judge)
          and [o["id"] for o in record["order"]] == order)
    print({"record": record_file, "find": len(find), "judge": len(judge), "swaps": len(record["swaps"]),
           "split_as_recorded": ok})
    return ok


ids = [r["id"] for r in records()]
ok = check(dev_round("third_round"), [i for i in ids if third_round(i)], "split.json")
ok = check(dev_round("fourth_round"), [i for i in ids if fourth_round(i)], "fourth_round_split.json") and ok
sys.exit(0 if ok else 1)
