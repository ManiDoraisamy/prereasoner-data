"""Totals only (walled sets: no question, id or answer is printed): on the public rows of the accuracy table, how many
questions does no system answer right, and how do the systems' right sets overlap. Reads committed records' flags only."""
import collections
import gzip
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[5] / "regress" / "sets" / "public" / "records"


def load(rel):
    out = {}
    with gzip.open(ROOT / rel, "rt", encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                row = json.loads(line)
                out[row["id"]] = row
    return out


SETS = {
    "wtq-test": {
        "engine": "2026-12-05-605293b5/wtq-test/prereasoner.jsonl.gz",
        "models": {
            "neon-sql": "2026-11-22-benchmark/wtq-test/neon.jsonl.gz",
            "opus-sql": "2026-11-22-benchmark/wtq-test/opus.jsonl.gz",
            "neon-answer": "2026-11-30-answer/wtq-test/neon-answer.jsonl.gz",
            "opus-answer": "2026-11-30-answer/wtq-test/opus-answer.jsonl.gz",
            "fable-answer": "2026-11-30-fable/wtq-test/fable-answer.jsonl.gz",
            "haiku-sql": "2026-11-30-haiku/wtq-test/haiku.jsonl.gz",
            "haiku-answer": "2026-11-30-haiku/wtq-test/haiku-answer.jsonl.gz",
            "sonnet-sql": "2026-11-30-sonnet/wtq-test/sonnet.jsonl.gz",
            "sonnet-answer": "2026-11-30-sonnet/wtq-test/sonnet-answer.jsonl.gz",
        },
    },
    "databench-test": {
        "engine": "2026-12-05-605293b5/databench-test/prereasoner.jsonl.gz",
        "models": {
            "neon-sql": "2026-11-22-benchmark/databench-test/neon.jsonl.gz",
            "opus-sql": "2026-11-22-benchmark/databench-test/opus.jsonl.gz",
            "neon-answer": "2026-11-30-answer/databench-test/neon-answer.jsonl.gz",
            "opus-answer": "2026-11-30-answer/databench-test/opus-answer.jsonl.gz",
            "fable-answer": "2026-11-30-fable/databench-test/fable-answer.jsonl.gz",
            "haiku-sql": "2026-11-30-haiku/databench-test/haiku.jsonl.gz",
            "haiku-answer": "2026-11-30-haiku/databench-test/haiku-answer.jsonl.gz",
            "sonnet-sql": "2026-11-30-sonnet/databench-test/sonnet.jsonl.gz",
            "sonnet-answer": "2026-11-30-sonnet/databench-test/sonnet-answer.jsonl.gz",
        },
    },
    "hitab-test": {
        "engine": "2026-12-05-605293b5/hitab-test/prereasoner.jsonl.gz",
        "models": {
            "haiku-sql(regraded)": "2026-12-04-hitab-graded/hitab-test/haiku.jsonl.gz",
            "haiku-answer": "2026-12-02-hitab/hitab-test/haiku-answer.jsonl.gz",
        },
    },
}

for name, spec in SETS.items():
    engine = load(spec["engine"])
    print(f"\n===== {name}: engine record {len(engine)} questions")
    print("  engine kind:", dict(collections.Counter(row.get("kind") for row in engine.values())))
    print("  engine level:", dict(collections.Counter(row.get("level") for row in engine.values())))
    scopes = {"all": set(engine)}
    refused = {i for i, row in engine.items() if row.get("kind") in ("refused", "too large", "over the limit") or row.get("level") in (None, "refused")}
    if refused and len(refused) < len(engine):
        scopes["within the upload limit"] = set(engine) - refused
    models = {}
    for label, rel in spec["models"].items():
        try:
            models[label] = load(rel)
        except FileNotFoundError:
            print("  missing", rel)
    for scope, ids in scopes.items():
        n = len(ids)
        first = {i for i in ids if engine[i].get("engine")}
        served = {i for i in ids if engine[i].get("served")}
        clicked = {i for i in ids if engine[i].get("clicked") or engine[i].get("served")}
        print(f"  -- scope {scope}: {n} questions; engine first {len(first)}, served {len(served)}"
              + (f", with every Retry {len(clicked)}" if any("clicked" in engine[i] for i in ids) else ""))
        full, right = {}, {}
        for label, rows in models.items():
            covered = ids & set(rows)
            good = {i for i in covered if rows[i].get("right")}
            outcomes = collections.Counter(rows[i].get("outcome") for i in covered)
            print(f"     {label:22s} covered {len(covered):4d}  right {len(good):4d}  outcomes {dict(outcomes)}")
            right[label] = good
            if len(covered) == n:
                full[label] = good
        if not full:
            continue
        any_model = set().union(*full.values())
        all_models = set(ids).intersection(*full.values())
        print(f"     systems covering the whole scope: {sorted(full)}")
        print(f"     no model right: {n - len(any_model)}; of them engine first right {len(first - any_model)}, served right {len(served - any_model)}")
        print(f"     NO SYSTEM right (no model, engine served wrong): {n - len(any_model | served)}  -> union right {len(any_model | served)} of {n}")
        print(f"     every model right: {len(all_models)}; of them engine first wrong {len(all_models - first)}, served wrong {len(all_models - served)}")
        frontier = [label for label in full if label.split("-")[0] in ("neon", "opus")]
        if frontier:
            f_any = set().union(*(full[label] for label in frontier))
            f_all = set(ids).intersection(*(full[label] for label in frontier))
            print(f"     frontier only {frontier}: none right {n - len(f_any)} (engine first right on {len(first - f_any)}, served {len(served - f_any)});"
                  f" all right {len(f_all)} (engine first wrong on {len(f_all - first)}, served wrong {len(f_all - served)})")
            sql = [label for label in frontier if label.endswith("-sql")]
            if len(sql) == 2:
                both = full[sql[0]] & full[sql[1]]
                neither = ids - (full[sql[0]] | full[sql[1]])
                print(f"     the table's two columns {sql}: both right {len(both)}, neither right {len(neither)}"
                      f" (engine first right on {len(first & neither)} of those, served {len(served & neither)});"
                      f" engine first wrong while both right {len(both - first)}, served wrong while both right {len(both - served)}")
