"""The value-level types candidate (training/kb_tables/dims.py) against the column-text head (engine/data/kb_table_head)
and the Decisions API's column question (engine/kb_columns.py decide_tables), each alone, on the same frozen inputs:

  T1  single held-out names (one value, no header): right when the type named is one the name holds
  T2  columns of 12 held-out names of one type, no header: right when the column's type is that type
  T3  SemTab Tough Tables, every column the typing reads (its header, the values its share is read on): SemTab's own
      CTA credit for the type named (its class by knowledgebase."types"), on columns whose label is a concrete class;
      columns labelled by an abstract class (intangible entity, region of space, information, person or
      organization, set) counted apart
  T4  held-out confusers (medications, occupations, offices, events, diseases, awards): right when typed as nothing,
      or as a type the name holds
  T6  on right T2 and T3 columns, the share of values the column rule reports as violating the column's type

The candidate names, per value, the most specific type that fires (at or over its threshold; a type under another by
the hierarchy is more specific); per column, the most specific type firing on half its values or more, the larger
share then the higher mean between unrelated types. Decisions answers are recorded by body hash in EXP/calls.

usage: python -m training.kb_tables.dims_eval EXP [--out EXP/out]"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ABSTRACT = {"Q25400796", "Q112966864", "Q11028", "Q106559804", "Q28813620"}
SHARE = 0.5


class Candidate:
    def __init__(self, out: Path):
        meta = json.loads((out / "dims.json").read_text(encoding="utf-8"))
        self.types = meta["types"]
        self.thresholds = np.array([meta["thresholds"][t] for t in self.types])
        self.under = {t: set(meta["hierarchy"].get(t, ())) for t in self.types}
        texts = json.loads((out / "scores_texts.json").read_text(encoding="utf-8"))
        scores = np.load(out / "scores.npz")["scores"].astype(np.float32)
        self.score = {text: scores[i] for i, text in enumerate(texts)}

    def specific(self, names):
        """Of ``names``, those no other of them lies under."""
        names = set(names)
        return [t for t in names if not any(t in self.under[o] for o in names if o != t)]

    def value(self, text):
        row = self.score[text]
        fired = [t for j, t in enumerate(self.types) if row[j] >= self.thresholds[j]]
        best = self.specific(fired)
        return max(best, key=lambda t: row[self.types.index(t)]) if best else None

    def fires(self, text):
        row = self.score[text]
        return {t for j, t in enumerate(self.types) if row[j] >= self.thresholds[j]}

    def column(self, values):
        fired = [self.fires(v) for v in values]
        share = Counter(t for f in fired for t in f)
        held = [t for t, n in share.items() if n >= SHARE * len(values)]
        best = self.specific(held)
        if not best:
            return None
        mean = {t: float(np.mean([self.score[v][self.types.index(t)] for v in values])) for t in best}
        return max(best, key=lambda t: (share[t], mean[t]))

    def violations(self, values, typed):
        allowed = {typed} | {t for t in self.types if typed in self.under[t]}
        return sum(not (self.fires(v) & allowed) for v in values)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("exp", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    exp, out = args.exp, args.out or args.exp / "out"
    import engine.llm as llm
    from engine.kb_columns import decide_tables, kb_columns
    from regress import eval_sets
    from regress.run_dev_decisions import Replay
    (exp / "calls").mkdir(exist_ok=True)
    llm.DECISIONS_TRANSPORT = Replay(eval_sets.CallStore(exp / "calls", "dims-eval"), exp / "calls-misses", True)
    candidate = Candidate(out)
    head = kb_columns()
    tests = json.loads((exp / "tests.json").read_text(encoding="utf-8"))
    semtab = json.loads((exp / "semtab.json").read_text(encoding="utf-8"))
    types = json.loads((exp / "types.json").read_text(encoding="utf-8"))["types"]
    qid_of = {t["type"]: t["qid"] for t in types}
    options = candidate.types + ["none"]
    head_type = {"state": "U.S. state"}                              # the head names the words type; the type is U.S. state

    def decisions(name, columns):
        batches = [columns[at:at + 10] for at in range(0, len(columns), 10)]
        with ThreadPoolExecutor(8) as pool:
            answers = list(pool.map(lambda batch: decide_tables(name, batch, options), batches))
        return [found for batch in answers for found in batch]

    def heads(columns):
        return [head_type.get(found, found) for found, _score in head.tables(columns)]

    report = {}
    # T1
    t1 = tests["t1"]
    cols = [("", [i["text"]]) for i in t1]
    h, d = heads(cols), decisions("single names", cols)
    c = [candidate.value(i["text"]) for i in t1]
    per = defaultdict(Counter)
    for item, hh, dd, cc in zip(t1, h, d, c):
        pos = set(item["pos"])
        per[item["type"]]["n"] += 1
        for who, got in (("head", hh), ("decisions", dd), ("dims", cc)):
            per[item["type"]][who] += got in pos
            per[item["type"]][who + " none"] += got is None
    report["t1"] = {t: dict(v) for t, v in per.items()}
    # T2
    t2 = tests["t2"]
    cols = [("", col["values"]) for col in t2]
    h, d = heads(cols), decisions("columns of names", cols)
    c = [candidate.column(col["values"]) for col in t2]
    per2 = defaultdict(Counter)
    violating = Counter()
    for col, hh, dd, cc in zip(t2, h, d, c):
        per2[col["type"]]["n"] += 1
        for who, got in (("head", hh), ("decisions", dd), ("dims", cc)):
            per2[col["type"]][who] += got == col["type"]
        if cc == col["type"]:
            violating["cells"] += len(col["values"])
            violating["violating"] += candidate.violations(col["values"], cc)
    report["t2"] = {t: dict(v) for t, v in per2.items()}
    # T4
    t4 = tests["t4"]
    cols = [("", [i["text"]]) for i in t4]
    h, d = heads(cols), decisions("single names", cols)
    c = [candidate.value(i["text"]) for i in t4]
    t4r = Counter()
    for item, hh, dd, cc in zip(t4, h, d, c):
        pos = set(item["pos"])
        for who, got in (("head", hh), ("decisions", dd), ("dims", cc)):
            t4r[who] += got is None or got in pos
    t4r["n"] = len(t4)
    report["t4"] = dict(t4r)
    # T3
    data = eval_sets.semtab_2t()
    t3 = Counter()
    diffs = []
    by_table = defaultdict(list)
    for col in semtab:
        by_table[col["table"]].append(col)
    for table, columns in sorted(by_table.items()):
        cols = [(col["header"], col["values"]) for col in columns]
        h, d = heads(cols), decisions(table, cols)
        c = [candidate.column(col["values"]) for col in columns]
        for col, hh, dd, cc in zip(columns, h, d, c):
            truth = data["cta"].get((table, col["position"]))
            if truth is None:
                continue
            bucket = "abstract" if truth[0] in ABSTRACT else "concrete"
            t3[bucket, "n"] += 1
            credits = {}
            for who, got in (("head", hh), ("decisions", dd), ("dims", cc)):
                credit = eval_sets.semtab_cta_column(truth, qid_of[got], data["ancestors"], data["descendants"]) if got in qid_of else 0.0
                credits[who] = credit
                t3[bucket, who, "named"] += got is not None
                t3[bucket, who, "right"] += credit > 0
                t3[bucket, who, "credit"] += credit
            if bucket == "concrete" and credits["dims"] > 0:
                violating["cells"] += len(col["values"])
                violating["violating"] += candidate.violations(col["values"], cc)
            if bucket == "concrete" and (credits["dims"] > 0) != (credits["decisions"] > 0):
                diffs.append({"table": table, "column": col["header"], "truth": truth[0], "values": col["values"][:4],
                              "head": hh, "decisions": dd, "dims": cc})
    report["t3"] = {" ".join(map(str, k)): round(v, 2) if isinstance(v, float) else v for k, v in t3.items()}
    report["t3_differences"] = diffs
    report["t6"] = dict(violating)
    (out / "evaluation.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    def total(part, who):
        return sum(v.get(who, 0) for v in report[part].values())
    print(f"T1 single names: n={total('t1', 'n')}  head {total('t1', 'head')}  Decisions {total('t1', 'decisions')}  dims {total('t1', 'dims')}")
    print(f"T2 columns:      n={total('t2', 'n')}  head {total('t2', 'head')}  Decisions {total('t2', 'decisions')}  dims {total('t2', 'dims')}")
    print(f"T4 confusers:    n={t4r['n']}  head {t4r['head']}  Decisions {t4r['decisions']}  dims {t4r['dims']}")
    for bucket in ("concrete", "abstract"):
        print(f"T3 SemTab {bucket}: n={t3[bucket, 'n']}  " + "  ".join(
            f"{who} right {t3[bucket, who, 'right']} (credit {t3[bucket, who, 'credit']:.1f})" for who in ("head", "decisions", "dims")))
    print(f"T6 violating cells on right columns: {violating['violating']} of {violating['cells']}")
    print("T1 per type (n | head | Decisions | dims):")
    for t, v in sorted(report["t1"].items()):
        print(f"   {t:34s} {v['n']:4d} | {v.get('head', 0):4d} | {v.get('decisions', 0):4d} | {v.get('dims', 0):4d}")
    print("T2 per type (n | head | Decisions | dims):")
    for t, v in sorted(report["t2"].items()):
        print(f"   {t:34s} {v['n']:4d} | {v.get('head', 0):4d} | {v.get('decisions', 0):4d} | {v.get('dims', 0):4d}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
