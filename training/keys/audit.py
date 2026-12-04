"""The audit a fitted key head must pass before it is promoted (training/keys/promote.py refuses one without it).

It reads the labels the head was fitted on, never the head's scores on the held-out halves:

  never judged   a candidate of the fitted half, as the database has it, labelled not a key, that the fit itself holds a
                 key out of fold (JUDGE_FLOOR or more) and no judge has read. Until 2026-12-03 only the pairs a detector
                 found on Spider's held-out half were judged: the fitted half taught hr_1's departments.location_id ->
                 locations.location_id and car_retails' orderdetails.ordernumber -> orders.ordernumber as no keys, and
                 the head held apartment_bookings.apt_id -> apartments.apt_id at 0.32.
  half judged    a pair of a judges' chunk (data/inputs/judge/chunk_*.jsonl) that both judges have not read: it would
                 count as undecided with nobody having said so.
  two corpora    a database's name in both corpora, or a database on both sides of the split.

Notes (reported, no defect): keys a database declares in both directions, and declared keys the fit holds under
LOW_FLOOR out of fold (a declared key may be wrong: cars declares data.ID -> price.ID).

Writes data/<experiment>/audit.json: {"ok", "defects", "notes", "examples", "labels": the labels' identity
(training.keys.features labels_identity), "head": the candidate's name}.

usage: python -m training.keys.audit EXPERIMENT [--name head]"""
from __future__ import annotations

import argparse
import json
from collections import Counter

import numpy as np

from training.keys.features import CORPORA, DATA, INPUTS, TESTS, databases, held_out, labels_identity, truth, verdicts

JUDGE_FLOOR = 0.3          # the out-of-fold probability at which an unjudged negative must be judged
LOW_FLOOR = 0.05           # a declared key under this out of fold is listed
SHOWN = 40
VERDICTS = ("right", "wrong", "undecided", "unsure")      # "unsure" is the first chunks' word for undecided


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("experiment")
    parser.add_argument("--name", default="head")
    args = parser.parse_args(argv)
    folder = DATA / args.experiment
    rows = json.loads((folder / "features.json").read_text(encoding="utf-8"))["rows"]
    held = np.load(folder / f"{args.name}_oof.npz")
    oof = dict(zip((int(i) for i in held["rows"]), (float(p) for p in held["p"])))
    labels, judged = truth(), verdicts()
    defects, notes, examples = Counter(), Counter(), {"never judged": [], "half judged": [], "declared both ways": [], "declared, held low": []}
    for i, p in sorted(oof.items()):
        row = rows[i]
        if row["mode"] != "clean":
            continue
        k, name = tuple(row["key"]), ".".join(row["key"][:2]) + " -> " + ".".join(row["key"][2:])
        true = k in labels[(row["corpus"], row["db"])]
        if not true and p >= JUDGE_FLOOR and (row["db"], *k) not in judged:
            defects["never judged"] += 1
            examples["never judged"].append([round(p, 2), row["db"], name])
        if true and p < LOW_FLOOR and (row["db"], *k) not in judged:
            notes["declared, held low"] += 1
            examples["declared, held low"].append([round(p, 3), row["db"], name])
    said = {"a": {}, "b": {}}
    for judge in "ab":
        for path in sorted((INPUTS / "judge").glob(f"judge_{judge}_*.json")):
            said[judge].update(json.loads(path.read_text(encoding="utf-8")))
    for path in sorted((INPUTS / "judge").glob("chunk_*.jsonl")):
        for line in path.open(encoding="utf-8"):
            if line.strip():
                pair = json.loads(line)["pair"]
                if not all((said[judge].get(pair) or {}).get("verdict") in VERDICTS for judge in "ab"):
                    defects["half judged"] += 1
                    examples["half judged"].append([path.name, pair])
    seen: dict[str, str] = {}
    for corpus in (*CORPORA, *TESTS):
        for db in databases(corpus):
            if seen.setdefault(db["db"], corpus) != corpus:
                defects["two corpora"] += 1
            declared = {tuple(part.lower() for part in key) for key in db["keys"]}
            for a, b, c, d in sorted(declared):
                if (c, d, a, b) in declared and (a, b) < (c, d):
                    notes["declared both ways"] += 1
                    examples["declared both ways"].append([db["db"], f"{a}.{b} <-> {c}.{d}"])
    fitted = {rows[i]["db"] for i in oof}
    if any(held_out(name) for name in fitted):
        defects["two corpora"] += 1
    report = {"ok": not defects, "head": args.name, "labels": labels_identity(), "defects": dict(defects), "notes": dict(notes),
              "examples": {name: sorted(held, reverse=name == "never judged")[:SHOWN] for name, held in examples.items() if held}}
    (folder / "audit.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    print(f"audit {'ok' if report['ok'] else 'FAILED'}: defects {dict(defects)}, notes {dict(notes)}", flush=True)
    for name, held in report["examples"].items():
        if name in defects:
            for example in held[:SHOWN]:
                print("  ", name, example)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
