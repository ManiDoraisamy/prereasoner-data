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
  T5  (--t5) DataBench dev's columns: the SQL base type by the parser (engine/kb_columns.py column_sql_type) and by
      the Decisions API, against DataBench's own types
  --words  the words arm on T1 to T4: types by knowledgebase membership (``words_arm``)

The candidate names, per value, the most specific type that fires (at or over its threshold; a type under another by
the hierarchy is more specific); per column, the most specific type firing on half its values or more, the larger
share then the higher mean between unrelated types. Decisions answers are recorded by body hash in EXP/calls.

usage: python -m training.kb_tables.dims_eval EXP [--out EXP/out] [--t5 | --words]"""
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
T5_ROWS = 2000             # a DataBench column's first rows the parser reads (the Decisions API sees 12 of their values)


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


def _arrow_sql(kind) -> str:
    """DataBench's own column type (its parquet's arrow type, cast by the Lector reader) in SQL's terms: integers
    INTEGER, floats NUMERIC, timestamps TIMESTAMP, dates DATE, booleans BOOLEAN; categories, strings and lists TEXT."""
    import pyarrow as pa
    if pa.types.is_integer(kind):
        return "INTEGER"
    if pa.types.is_floating(kind) or pa.types.is_decimal(kind):
        return "NUMERIC"
    if pa.types.is_timestamp(kind):
        return "TIMESTAMP"
    if pa.types.is_date(kind):
        return "DATE"
    return "BOOLEAN" if pa.types.is_boolean(kind) else "TEXT"


def t5(exp: Path, out: Path) -> dict:
    """T5: every column of DataBench's dev datasets (050-065), its SQL type by the parser (engine/kb_columns.py
    column_sql_type over the cells as the loader reads them, the first T5_ROWS rows) and by the Decisions API asked the
    SQL type of the column as the head reads it (its header and 12 of its distinct cells, ten columns a call), each
    against DataBench's own type. Right by family (a number, a day, a boolean, text) and exactly."""
    import pyarrow.parquet as pq

    from engine.kb_columns import SQL_FAMILIES, column_sql_type, column_text, sql_type_shares
    from engine.llm import LLMUnavailable, decide
    from regress import eval_sets
    family = {kind: members[0] for members in SQL_FAMILIES for kind in members}
    criteria = {"INTEGER": "whole numbers", "NUMERIC": "numbers with a fractional part",
                "DATE": "calendar days (or months) with their year", "TIMESTAMP": "calendar days with a time of day",
                "BOOLEAN": "true or false", "TEXT": "text: names, categories, codes, free text, lists"}
    columns = []
    for n in eval_sets.DATABENCH_SPLITS["dev"]:
        folder = next(eval_sets._databench_root().glob(f"{n:03d}_*"))
        source = pq.ParquetFile(folder / "all.parquet")
        frame = source.read_row_group(0).slice(0, T5_ROWS).to_pandas()
        for field in source.schema_arrow:
            cells = [eval_sets._databench_cell(v) for v in frame[field.name]]
            filled = [str(c).strip() for c in cells if c is not None and str(c).strip()]
            columns.append({"table": folder.name, "header": field.name, "truth": _arrow_sql(field.type),
                            "arrow": str(field.type), "cells": filled,
                            "parser": column_sql_type(sql_type_shares(filled)) if filled else "TEXT"})

    def ask(batch):
        state = {"table": batch[0]["table"],
                 "columns": [{"id": f"c{i}", "text": column_text(c["header"], c["cells"])} for i, c in enumerate(batch)]}
        questions = {f"c{i}": {"instructions": f"Which SQL type holds the values of the column c{i}?", "criteria": criteria}
                     for i in range(len(batch))}
        try:
            answer = decide(state, questions)
        except LLMUnavailable:
            return [None] * len(batch)
        return [max(sorted(answer.fields[f"c{i}"]), key=lambda o: answer.fields[f"c{i}"][o]) for i in range(len(batch))]
    batches = []
    for table in dict.fromkeys(c["table"] for c in columns):
        held = [c for c in columns if c["table"] == table]
        batches += [held[at:at + 10] for at in range(0, len(held), 10)]
    with ThreadPoolExecutor(8) as pool:
        for batch, answers in zip(batches, pool.map(ask, batches)):
            for column, answer in zip(batch, answers):
                column["decisions"] = answer
    result = Counter()
    misses = []
    for c in columns:
        result["n"] += 1
        result[c["truth"], "n"] += 1
        for who in ("parser", "decisions"):
            got = c[who]
            result[who, "exact"] += got == c["truth"]
            result[who, "family"] += got is not None and family[got] == family[c["truth"]]
            result[c["truth"], who, "family"] += got is not None and family[got] == family[c["truth"]]
        if c["parser"] is None or family[c["parser"]] != family[c["truth"]] or \
                (c["decisions"] is not None and family[c["decisions"]] != family[c["truth"]]):
            misses.append({k: c[k] for k in ("table", "header", "arrow", "truth", "parser", "decisions")} | {"values": c["cells"][:5]})
    report = {" ".join(map(str, k)) if isinstance(k, tuple) else k: v for k, v in result.items()}
    (out / "t5.json").write_text(json.dumps({"result": report, "misses": misses}, ensure_ascii=False, indent=1),
                                 encoding="utf-8", newline="\n")
    print(f"T5 DataBench dev columns: n={result['n']}  family right: parser {result['parser', 'family']}  Decisions "
          f"{result['decisions', 'family']}; exact: parser {result['parser', 'exact']}  Decisions {result['decisions', 'exact']}")
    for kind in ("INTEGER", "NUMERIC", "DATE", "TIMESTAMP", "BOOLEAN", "TEXT"):
        if result[kind, "n"]:
            print(f"   {kind:9s} n={result[kind, 'n']:4d}  parser {result[kind, 'parser', 'family']:4d}  Decisions {result[kind, 'decisions', 'family']:4d}")
    return report


def words_arm(exp: Path, out: Path) -> dict:
    """The words arm, on T1 to T4's inputs: a value is of type T when it is a word of T's knowledgebase table by
    meaning (engine/kb_columns.py ``KbColumns.nearest``: its own name, or its nearest word at T's floor; no Decisions
    call), and a column is of the most specific type half its values are words of (the larger share, then the name,
    between unrelated types). Only the types whose table holds words can be named; the rest are counted wrong."""
    from engine.kb_columns import kb_columns
    from regress import eval_sets
    meta = json.loads((out / "dims.json").read_text(encoding="utf-8"))
    type_of = {words: t for t, words in meta["words_types"].items()}
    under = {t: set(meta["hierarchy"].get(t, ())) for t in meta["types"]}
    kb = kb_columns()
    tables = [w for w in kb.words if w in type_of]
    tests = json.loads((exp / "tests.json").read_text(encoding="utf-8"))
    semtab = json.loads((exp / "semtab.json").read_text(encoding="utf-8"))
    cells = sorted({i["text"] for i in tests["t1"]} | {i["text"] for i in tests["t4"]} | {v for c in tests["t2"] for v in c["values"]}
                   | {v for c in semtab for v in c["values"]})
    from engine.program.stock import stock_reader
    for at in range(0, len(cells), 4096):
        stock_reader().encode(cells[at:at + 4096])
        print(f"  encoded {min(at + 4096, len(cells))}/{len(cells)}", flush=True)
    held = {}
    for table in tables:
        held[type_of[table]] = set(kb.nearest(cells, table))
        print(f"  {table}: {len(held[type_of[table]])} cells are its words", flush=True)

    def specific(names):
        return [t for t in names if not any(t in under[o] for o in names if o != t)]

    def column(values):
        values = [v for v in dict.fromkeys(values) if v]
        share = {t: sum(v in words for v in values) / len(values) for t, words in held.items()} if values else {}
        best = specific([t for t, s in share.items() if s >= SHARE])
        return max(best, key=lambda t: (share[t], t)) if best else None

    report = {"t1": Counter(), "t2": Counter(), "t4": Counter(), "t3": Counter()}
    for item in tests["t1"]:
        got = column([item["text"]])
        report["t1"]["n"] += 1
        report["t1"]["right"] += got in set(item["pos"])
    for col in tests["t2"]:
        report["t2"]["n"] += 1
        report["t2"]["right"] += column(col["values"]) == col["type"]
    for item in tests["t4"]:
        got = column([item["text"]])
        report["t4"]["n"] += 1
        report["t4"]["right"] += got is None or got in set(item["pos"])
    data = eval_sets.semtab_2t()
    qid_of = {t: q for t, q in meta["qids"].items()}
    for col in semtab:
        truth = data["cta"].get((col["table"], col["position"]))
        if truth is None or truth[0] in ABSTRACT:
            continue
        got = column(col["values"])
        credit = eval_sets.semtab_cta_column(truth, qid_of[got], data["ancestors"], data["descendants"]) if got else 0.0
        report["t3"]["n"] += 1
        report["t3"]["right"] += credit > 0
        report["t3"]["credit"] += credit
    report = {k: dict(v) for k, v in report.items()}
    (out / "words_arm.json").write_text(json.dumps(report, indent=1), encoding="utf-8", newline="\n")
    print("words arm:", report)
    return report


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("exp", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--t5", action="store_true", help="only T5, the SQL base types on DataBench dev")
    parser.add_argument("--words", action="store_true", help="only the words arm on T1 to T4")
    args = parser.parse_args(argv)
    exp, out = args.exp, args.out or args.exp / "out"
    if args.words:
        words_arm(exp, out)
        return 0
    import engine.llm as llm
    from engine.kb_columns import decide_tables, kb_columns
    from regress import eval_sets
    from regress.run_dev_decisions import Replay
    (exp / "calls").mkdir(exist_ok=True)
    llm.DECISIONS_TRANSPORT = Replay(eval_sets.CallStore(exp / "calls", "dims-eval"), exp / "calls-misses", True)
    if args.t5:
        t5(exp, out)
        return 0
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
