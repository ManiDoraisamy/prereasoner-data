"""How long is the tail of query shapes in SQUALL, the human-written SQL for WikiTableQuestions' training questions
(review of 2026-12-06)?

usage (repository root): python regress/sets/reviews/2026-12-06/scripts/squall_shapes.py [squall.json]
(default: the file ``python -m regress.eval_sets fetch squall`` pins, under PREREASONER_DATASETS)

A shape is the query with each column reduced to the kind of cell part SQUALL reads from it (its suffix: _number,
_first, _list, ...; or every column alike), its strings and numbers made anonymous. Prints how many shapes hold how
many of the 11,276 queries and, held out by table in five folds, how many questions' shapes the other tables' queries
hold. Training questions only: no test question is read.
"""
import collections
import json
import random
import re
import sys
from pathlib import Path

if len(sys.argv) > 1:
    SOURCE = Path(sys.argv[1])
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[5]))
    from regress import eval_sets
    SOURCE = eval_sets.datasets() / eval_sets.SOURCES["squall"]["path"]

rows = json.loads(SOURCE.read_text(encoding="utf-8"))
print("queries", len(rows), "tables", len({r["tbl"] for r in rows}))

COLUMN = re.compile(r"^c\d+(_.+)?$")


def shape(entry, keep_kind=True):
    out = []
    for token in entry["sql"]:
        kind, text = token[0], token[1]
        if kind == "Column":
            m = COLUMN.match(text)
            if m:
                out.append("c" + ((m.group(1) or "") if keep_kind else ""))
            else:
                out.append(text)          # id, agg
        elif kind.startswith("Literal.String"):
            out.append("'v'")
        elif kind.startswith("Literal.Number"):
            out.append("n")
        else:
            out.append(text.lower())
    return " ".join(out)


for keep_kind in (True, False):
    label = "with the column's part kind" if keep_kind else "columns all alike"
    shapes = collections.Counter(shape(r, keep_kind) for r in rows)
    n = len(rows)
    print(f"\n== shapes, {label}: {len(shapes)} distinct over {n} queries")
    ordered = shapes.most_common()
    acc = 0
    marks = {10, 25, 50, 100, 200, 500, 1000}
    for i, (_s, c) in enumerate(ordered, 1):
        acc += c
        if i in marks:
            print(f"   the {i} most common shapes hold {acc} queries ({acc / n:.1%})")
    once = sum(1 for c in shapes.values() if c == 1)
    print(f"   shapes used once: {once} ({once / n:.1%} of the queries)")
    for need in (0.80, 0.90, 0.95):
        acc = 0
        for i, (_s, c) in enumerate(ordered, 1):
            acc += c
            if acc / n >= need:
                print(f"   {need:.0%} of the queries need the {i} most common shapes")
                break

    # held out by table: a question on a table no training fold holds; is its shape one the other folds hold?
    tables = sorted({r["tbl"] for r in rows})
    random.Random(7).shuffle(tables)
    fold_of = {t: i % 5 for i, t in enumerate(tables)}
    seen_any = seen_3 = seen_10 = total = 0
    for fold in range(5):
        train = collections.Counter(shape(r, keep_kind) for r in rows if fold_of[r["tbl"]] != fold)
        for r in rows:
            if fold_of[r["tbl"]] != fold:
                continue
            total += 1
            c = train.get(shape(r, keep_kind), 0)
            seen_any += c >= 1
            seen_3 += c >= 3
            seen_10 += c >= 10
    print(f"   held out by table (5 folds): a shape the other tables' queries hold at least once {seen_any / total:.1%}, "
          f"3 times {seen_3 / total:.1%}, 10 times {seen_10 / total:.1%}")

# what the queries use (each query counted once per feature)
feat = collections.Counter()
for r in rows:
    toks = [(t[0], t[1].lower()) for t in r["sql"]]
    text = " ".join(t[1] for t in toks)
    cols = [t[1] for t in toks if t[0] == "Column"]
    feat["a derived part of a cell (number, first, list, year, ...)"] += any(COLUMN.match(c) and "_" in c for c in cols)
    feat["a select inside a select"] += text.count("select") > 1
    feat["arithmetic ( + - * / )"] += bool(re.search(r" [-+*/] ", text))
    feat["union / intersect / except"] += bool(re.search(r"\b(union|intersect|except)\b", text))
    feat["group by"] += "group by" in text
    feat["abs / length / other function"] += bool(re.search(r"\b(abs|length|julianday|strftime|substr)\b", text))
print("\n== what a query uses (of", len(rows), ")")
for k, v in feat.most_common():
    print(f"   {k}: {v} ({v / len(rows):.1%})")
