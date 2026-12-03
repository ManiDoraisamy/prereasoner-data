"""The typed column head (training/kb_tables/typed_head.py) against the knowledgebase-table head in place
(engine/data/kb_table_head) and the Decisions API's column question (engine/kb_columns.py decide_tables), each alone,
on the same texts (EXP/eval_texts.json):

  G1  SemTab's Tough Tables, every column the typing reads with its header: SemTab's own CTA credit for the type named,
      on the columns labelled by a concrete class; those labelled by an abstract class counted apart
  G2  the 450 headerless columns of 12 held-out names of one type: right when the type named is the column's or one
      nearly all of that type's items hold (its parent, EXP/implies.json)
  G3  the real-workbook validation columns no fit trained on: the table named among the 23 the judges were asked
      against the judged one; every added type fired on a column judged none is listed
  G4  the promoted head's held-out multilingual columns (countries and cities in 15 languages)
  G5  60 headerless columns of held-out confusers (medications, occupations, offices, events, diseases, awards): typed
      nothing, or a type half the column's items hold

  (baselines: regress/sets/kb_types/baselines.json, the knowledgebase-table head's and the Decisions API's column
   question's answer for every test column, written before any fit by this module's baselines step at cf612062, the
   Decisions answers on the real workbook columns added at 0639b6dd; both models are gone from serving since)
  memberships EXP                 each test column's share of cells that are words of each knowledgebase table
  score EXP                       the gates, from EXP/out/scores.npz and the baselines; EXP/out/evaluation.json

A column's type is the fired type no other fired type lies under, the higher score between unrelated ones
(engine/type_order.py most_specific). usage: python -m training.kb_tables.typed_eval memberships|score EXP [--words]"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from training.kb_tables import TABLES
from engine.type_order import most_specific
from training.kb_tables.typed_columns import NEARLY_ALL, TABLE_TYPE, under

ROOT = Path(__file__).resolve().parents[2]
SETS = ROOT / "regress" / "sets" / "kb_types"
ABSTRACT = {"Q25400796", "Q112966864", "Q11028", "Q106559804", "Q28813620"}
CONFIRMED_SHARE = 0.5      # the share of a column's cells that are words of a type that refines a fired one


def memberships(exp: Path) -> None:
    """Each test column's share of cells that are words of each knowledgebase table by meaning (engine/kb_columns.py
    ``KbColumns.nearest``: the cell's own name, or its nearest word at the table's floor; no Decisions call), read on
    the cells its text shows. SETS/memberships.json: {group: [{type: share} for each column]}, types named as the typed
    head names them (U.S. state for the words of state)."""
    from engine.kb_columns import kb_columns
    from engine.program.stock import stock_reader
    from training.kb_tables.typed_columns import cells_of
    texts = json.loads((exp / "eval_texts.json").read_text(encoding="utf-8"))
    kb = kb_columns()
    columns = {group: [cells_of(text)[1] for text in written] for group, written in texts.items()}
    cells = sorted({cell for group in columns.values() for column in group for cell in column})
    for start in range(0, len(cells), 2048):
        stock_reader().encode(cells[start:start + 2048])
        print(f"  encoded {min(start + 2048, len(cells))}/{len(cells)}", flush=True)
    words = {TABLE_TYPE.get(table, table): set(kb.nearest(cells, table)) for table in kb.words if table != "type"}
    out = {}
    for group, group_columns in columns.items():
        out[group] = [{t: round(sum(cell in held for cell in column) / len(column), 4) for t, held in words.items()
                       if any(cell in held for cell in column)} for column in group_columns]
    (SETS / "memberships.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8", newline="\n")
    print({group: sum(bool(c) for c in rows) for group, rows in out.items()})


def score(exp: Path, words: bool = False) -> dict:
    """The gates; with ``words`` the knowledgebase's membership refines a fired type: a type with a table that lies
    under a fired type is the column's too when CONFIRMED_SHARE of its cells are its words (SETS/memberships.json):
    'Gilroy; Morgantown; Somerville' fires administrative territorial entity, and 11 of its 12 cells are words of city,
    which lies under it."""
    from regress import eval_sets
    out = exp / "out"
    meta = json.loads((out / "typed_head.json").read_text(encoding="utf-8"))
    types = meta["types"]
    thresholds = np.array([meta["thresholds"][t] for t in types])
    implies = json.loads((SETS / "implies.json").read_text(encoding="utf-8"))
    below = under(implies)
    base = json.loads((SETS / "baselines.json").read_text(encoding="utf-8"))
    texts = json.loads((exp / "eval_texts.json").read_text(encoding="utf-8"))
    semtab = json.loads((SETS / "semtab.json").read_text(encoding="utf-8"))
    qid_of = {t["type"]: t["qid"] for t in json.loads((SETS / "types.json").read_text(encoding="utf-8"))["types"]}
    old = {TABLE_TYPE.get(table, table) for table in TABLES}
    scores = np.load(out / "scores.npz")
    shares = json.loads((SETS / "memberships.json").read_text(encoding="utf-8")) if words else {}
    parents = {t: {p for p in types if t in below.get(p, ())} for t in types}

    def picks(group, allowed=None):
        found = []
        for at, row in enumerate(scores[group].astype(np.float32)):
            fired = {t: float(row[k]) for k, t in enumerate(types) if row[k] >= thresholds[k] and (allowed is None or t in allowed)}
            if words:
                for t, share in shares[group][at].items():
                    if share >= CONFIRMED_SHARE and t in parents and (allowed is None or t in allowed) and parents[t] & set(fired):
                        fired[t] = max(fired.get(t, 0.0), float(row[types.index(t)]))
            found.append(most_specific(fired, below))
        return found

    report: dict = {}
    data = eval_sets.semtab_2t()
    g1 = Counter()
    typed = picks("t3")
    differences = []
    for col, row, got in zip(semtab, base["t3"], typed):
        truth = data["cta"].get((col["table"], col["position"]))
        if truth is None:
            continue
        bucket = "abstract" if truth[0] in ABSTRACT else "concrete"
        g1[bucket, "n"] += 1
        credits = {}
        for who, name in (("head", row["head"]), ("decisions", row["decisions"]), ("typed", got)):
            credit = eval_sets.semtab_cta_column(truth, qid_of[name], data["ancestors"], data["descendants"]) if name in qid_of else 0.0
            credits[who] = credit
            g1[bucket, who, "right"] += credit > 0
            g1[bucket, who, "wrong"] += name is not None and credit <= 0
            g1[bucket, who, "credit"] += credit
        if bucket == "concrete" and (credits["typed"] > 0) != (credits["decisions"] > 0):
            differences.append({"table": col["table"], "header": col["header"], "values": col["values"][:4], "truth": truth[0],
                                "head": row["head"], "decisions": row["decisions"], "typed": got, "typed_right": credits["typed"] > 0})
    report["g1"] = {" ".join(map(str, key)): round(value, 2) if isinstance(value, float) else value for key, value in g1.items()}
    report["g1_differences"] = differences

    def held(column_type, named):
        return named == column_type or (named in implies.get(column_type, {}) and implies[column_type][named] >= NEARLY_ALL)

    g2 = defaultdict(Counter)
    for row, got in zip(base["t2"], picks("t2")):
        g2[row["type"]]["n"] += 1
        for who, name in (("head", row["head"]), ("decisions", row["decisions"]), ("typed", got)):
            g2[row["type"]][who] += name is not None and held(row["type"], name)
            g2[row["type"]][who + " exact"] += name == row["type"]
            g2[row["type"]][who + " wrong"] += name is not None and not held(row["type"], name)
    report["g2"] = {t: dict(v) for t, v in g2.items()}

    g3 = Counter()
    added = []
    every = picks("real")
    for row, got, any_type, written in zip(base["real"], picks("real", old), every, texts["real"]):
        label = None if row["label"] == "none" else TABLE_TYPE.get(row["label"], row["label"])
        decided = row.get("decisions") if row.get("decisions") in old else None    # a type the judge was not asked: silent
        for who, name in (("head", row["head"]), ("decisions", decided), ("typed", got)):
            g3[who, "right" if name is not None and name == label else "silent on a typed column" if name is None and label
               else "silent on none" if name is None else "wrong (column is none)" if label is None else "wrong type"] += 1
            if name is not None and label is not None and name != label and implies.get(label, {}).get(name, 0.0) >= NEARLY_ALL:
                g3[who, "its parent"] += 1                                # 'human' for a column judged athlete
        if label is None and any_type is not None and any_type not in old:
            added.append({"type": any_type, "text": written[:160]})
    report["g3"] = {" | ".join(key): value for key, value in g3.items()}
    report["g3_added_types_on_none"] = added

    g4 = Counter()
    for row, got in zip(base["multilingual"], picks("multilingual", old)):
        g4["n"] += 1
        g4["head"] += row["head"] == row["table"]
        g4["typed"] += got == row["table"]
    report["g4"] = dict(g4)

    g5 = Counter()
    for row, got in zip(base["confusers"], picks("confusers")):
        g5["n"] += 1
        for who, name in (("head", row["head"]), ("decisions", row["decisions"]), ("typed", got)):
            g5[who] += name is None or name in row["holds"]
    report["g5"] = dict(g5)
    (out / ("evaluation_words.json" if words else "evaluation.json")).write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")

    def total(who):
        return sum(v.get(who, 0) for v in report["g2"].values())
    for bucket in ("concrete", "abstract"):
        print(f"G1 SemTab {bucket} n={g1[bucket, 'n']}: " + "  ".join(
            f"{who} right {g1[bucket, who, 'right']} wrong {g1[bucket, who, 'wrong']} (credit {g1[bucket, who, 'credit']:.1f})"
            for who in ("head", "decisions", "typed")))
    print(f"G2 headerless columns n={total('n')}: " + "  ".join(
        f"{who} right {total(who)} (exact {total(who + ' exact')}) wrong {total(who + ' wrong')}" for who in ("head", "decisions", "typed")))
    print("G3 real validation columns:", report["g3"])
    print(f"   added types fired on columns judged none: {len(added)}", Counter(a["type"] for a in added).most_common(12))
    print("G4 multilingual held-out:", report["g4"])
    print("G5 confuser columns typed nothing or a type they hold:", report["g5"])
    print("G2 per type (n | head | Decisions | typed):")
    for t, v in sorted(report["g2"].items()):
        print(f"   {t:38s} {v['n']:3d} | {v.get('head', 0):3d} | {v.get('decisions', 0):3d} | {v.get('typed', 0):3d}")
    return report


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("memberships", "score"))
    parser.add_argument("exp", type=Path)
    parser.add_argument("--words", action="store_true", help="score with the knowledgebase's membership as second evidence")
    args = parser.parse_args(argv)
    if args.step == "memberships":
        memberships(args.exp)
    else:
        score(args.exp, args.words)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
