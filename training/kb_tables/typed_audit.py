"""The audit a built set of the typed column head's columns passes before any lease (training/kb_tables/typed_lease.py
refuses a set without it). Every row of EXP/rows.jsonl.gz is read; each check counts the rows that fail it and keeps
a few of them. The checks are the defects the first sets carried (spider/results/RESULTS.md, 2026-12-03): five runs
were fitted on columns of football coaches labelled politician, of provinces labelled U.S. state, and of names headed
by their own label.

  form        a row is a header and cells, in training or validation, with a label of 0 or 1 on types of the order
  characters  a drawn row holds no control or format character and no replacement character
  cells       a drawn row holds 3 to 12 cells, none twice, none blank, each with a letter
  headers     a drawn row is headed by a type's name only where real training columns are
  held out    no drawn cell spells a held-out test name; no text is in both splits; a real workbook is in one split
              and none is a test workbook; no row is written as a test column
  labels      a drawn row's labels are those its names' items support: 1 where half are sure of the type (its own type
              by the draw), 0 where no more than one in ten is possible of it; an occupation's knowledgebase word has
              an item holding the occupation; no row is 1 on a type and 0 on a type it lies under
  cover       every type has training columns it is 1 on; no name is in more than REUSE of its type's columns
  test        the real gate's columns are the frozen baselines' (regress/sets/kb_types/baselines.json), in their order

Writes EXP/audit.json: {"ok", "defects": {check: count}, "examples", "notes", "rows_sha256"}; exits 1 on any defect.
usage: python -m training.kb_tables.typed_audit EXP --labels LABELS"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from training.kb_tables.typed_columns import (BUCKETS, HALF, JOINERS, ONE_IN_TEN, REPLACEMENT, SETS, TEST, VALIDATION, WORDS, Labels,
                                              bucket, cells_of, fold)

REUSE = 40                 # columns of one type a single name may stand in
KEPT = 5                   # failing rows kept as examples a check
DRAWN = ("drawn", "prominent", "confuser", "knowledgebase")


def audit(exp: Path, labels_dir: Path) -> dict:
    path = exp / "rows.jsonl.gz"
    rows = [json.loads(line) for line in gzip.open(path, "rt", encoding="utf-8")]
    labels = Labels(labels_dir, exp, WORDS)
    order = set(labels.order)
    occupations = set(labels.occupation_type.values())
    below = json.loads((exp / "hierarchy.json").read_text(encoding="utf-8"))
    above = defaultdict(set)
    for t, lower in below.items():
        for u in lower:
            above[u].add(t)
    real_headers = set(json.loads((exp / "real_headers.json").read_text(encoding="utf-8")))
    tests = json.loads((SETS / "tests.json").read_text(encoding="utf-8"))
    confuser_test = json.loads((SETS / "columns.json").read_text(encoding="utf-8"))["confusers"]
    held_out = ({fold(i["text"]) for i in tests["t1"]} | {fold(v) for c in tests["t2"] for v in c["values"]}
                | {fold(i["text"]) for i in tests["t4"]} | {fold(v) for c in confuser_test for v in c["values"]})
    evaluation = json.loads((exp / "eval_texts.json").read_text(encoding="utf-8"))
    test_texts = {text for group in evaluation.values() for text in group}
    type_names = {fold(t) for t in order}
    defects, examples = Counter(), defaultdict(list)

    def fail(check: str, row: dict, why: str = "") -> None:
        defects[check] += 1
        if len(examples[check]) < KEPT:
            examples[check].append(f"[{row['source']} {row['of']}] {row['text'][:140]}" + (f" | {why}" if why else ""))

    by_text, group_split, used = defaultdict(set), defaultdict(set), defaultdict(Counter)
    positives = Counter()
    for row in rows:
        header, cells = cells_of(row["text"])
        targets = row.get("targets") or {}
        if ": " not in row["text"] or row["split"] not in ("train", "validation") or not targets \
                or not set(targets) <= order or not set(targets.values()) <= {0, 1}:
            fail("form", row)
            continue
        by_text[row["text"]].add(row["split"])
        if row["text"] in test_texts:
            fail("held out: a row written as a test column", row)
        for lower, value in targets.items():
            for t in above[lower] if value == 1 else ():
                if targets.get(t) == 0:
                    fail("labels: 1 on a type and 0 on a type it lies under", row, f"{lower} is 1, {t} is 0")
        if row["split"] == "train":
            positives.update(t for t, v in targets.items() if v == 1)
        if row["real"]:
            group = row.get("group")
            if group is None or bucket(group) == TEST:
                fail("held out: a real row of a test workbook, or of none", row, str(group))
            elif (row["split"] == "validation") != (bucket(group) == VALIDATION):
                fail("held out: a real workbook in the wrong split", row, group)
            group_split[group].add(row["split"])
            continue
        if row["source"] not in DRAWN:
            fail("form", row, "an unknown source")
        if any(unicodedata.category(ch) in ("Cc", "Cf", "Co", "Cn") and ch not in JOINERS or ch == REPLACEMENT for ch in row["text"]):
            fail("characters", row)
        if not 3 <= len(cells) <= 12 or len(set(cells)) != len(cells) or any(not cell.strip() or not any(ch.isalpha() for ch in cell) for cell in cells):
            fail("cells", row)
        if fold(header) in type_names and fold(header) not in real_headers:
            fail("headers: a type's name no real training column bears", row)
        if any(fold(cell) in held_out for cell in cells):
            fail("held out: a cell spells a test name", row)
        names = row.get("names")
        if names is None or len(names) != len(cells):
            fail("form", row, "a drawn row without its names")
            continue
        if row["split"] == "train":
            used[row["of"]].update(names)
        if row["source"] == "knowledgebase":
            if row["of"] in occupations and any(not any(row["of"] in sure for sure, _any in labels.name_items(name)) for name in names):
                fail("labels: an occupation's word no item holding it bears", row)
            continue
        if row["source"] == "prominent":
            continue                                     # a best-known item's types are its own (prominent_types.jsonl)
        known = [(labels.name_items(name), labels.spelled(name)) for name in names if labels.name_items(name)]
        of = None if row["source"] == "confuser" else row["of"]
        for t, value in targets.items():
            if t == of:
                continue
            sure = possible_n = 0
            for found, words in known:
                meant = ([i for i in found if of in i[0]] or [i for i in found if of in i[1]] or found) if of else found
                sure += all(t in i[0] for i in meant)
                possible_n += any(t in i[1] for i in found) or t in words
            if value == 1 and not (known and sure >= HALF * len(known)):
                fail("labels: 1 on a type under half the names are sure of", row, f"{t}: {sure} of {len(known)}")
            if value == 0 and not (known and possible_n <= ONE_IN_TEN * len(known)):
                fail("labels: 0 on a type over one name in ten may be", row, f"{t}: {possible_n} of {len(known)}")
        if of is not None and targets.get(of) != 1:
            fail("labels: a drawn column not of its own type", row)
    for text, splits in by_text.items():
        if len(splits) > 1:
            defects["held out: a text in both splits"] += 1
    for group, splits in group_split.items():
        if len(splits) > 1:
            defects["held out: a real workbook in both splits"] += 1
    missing = sorted(t for t in order if not positives[t])
    if missing:
        defects["cover: a type no training column is 1 on"] = len(missing)
        examples["cover: a type no training column is 1 on"] = missing
    reused = {t: max(counts.values()) for t, counts in used.items() if counts and max(counts.values()) > REUSE}
    if reused:
        defects["cover: a name in more than REUSE of its type's columns"] = len(reused)
        examples["cover: a name in more than REUSE of its type's columns"] = [f"{t}: {n}" for t, n in sorted(reused.items())]
    base = json.loads((SETS / "baselines.json").read_text(encoding="utf-8"))["real"]
    written = [json.loads(line) for line in (exp / "real_validation.jsonl").open(encoding="utf-8")]
    frozen = {"U.S. state": "state"}                     # the baselines name the state table's type as it was named then
    if [row["label"] for row in written] != [frozen.get(row["label"], row["label"]) for row in base] or len(evaluation["real"]) != len(base):
        defects["test: the real gate's columns are not the frozen baselines'"] += 1
    headed = Counter()
    for row in rows:
        if not row["real"]:
            header = cells_of(row["text"])[0]
            headed["none" if not header else "a blank header's name" if header.startswith("Column ") else
                   "a type's name" if fold(header) in type_names else "a real column's"] += 1
    report = {"ok": not defects, "defects": dict(defects), "examples": dict(examples),
              "notes": {"rows": len(rows), "by split and source": {f"{s} {k}": n for (s, k), n in sorted(Counter((r["split"], r["source"]) for r in rows).items())},
                        "drawn rows' headers": dict(headed),
                        "training columns each type is 1 on": {t: positives[t] for t in labels.order},
                        "real training columns each type is 1 on": dict(Counter(t for r in rows if r["real"] and r["split"] == "train"
                                                                                for t, v in r["targets"].items() if v == 1)),
                        "real validation columns each type is 1 on": dict(Counter(t for r in rows if r["real"] and r["split"] == "validation"
                                                                                  for t, v in r["targets"].items() if v == 1)),
                        "buckets": BUCKETS},
              "rows_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    (exp / "audit.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    return report


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("exp", type=Path)
    parser.add_argument("--labels", type=Path, required=True)
    args = parser.parse_args(argv)
    report = audit(args.exp, args.labels)
    print(json.dumps({"ok": report["ok"], "defects": report["defects"], "examples": report["examples"]}, ensure_ascii=False, indent=1))
    print("rows", report["notes"]["rows"], report["notes"]["by split and source"])
    print("drawn rows' headers", report["notes"]["drawn rows' headers"])
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
