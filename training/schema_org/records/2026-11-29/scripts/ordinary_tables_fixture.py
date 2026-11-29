"""The ordinary-sheets fixture from every judgement so far: one line a text of a table of a training set (its set,
table, column and kind, the text's sha256, never the text) with the properties held right, held wrong and set aside.

A fire is right or wrong where two judges say so; where one says so and the other only doubts, a third judge's verdict
settles it if it is the same; anything else is set aside. A text longer than the encoder's 128 tokens is judged as cut
there, by all three. A specific property not listed for a text is one no head fired there.

usage: python -X utf8 build_fixture2.py TEXTS.jsonl OUT.jsonl PAIRS.jsonl [PAIRS.jsonl ...] -- NAME=VERDICTS.json [...]
  NAME is a, b or c (which judge), optionally with ':cut' for verdicts on the text as cut (they replace that judge's
  verdict on the whole text). Several files a judge are merged in order."""
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path

SETS = tuple(os.environ.get("SETS", "wtq-train,bird-train").split(","))     # the training sets the fixture holds
split = sys.argv.index("--")
texts_path, out_path, pair_files = sys.argv[1], sys.argv[2], sys.argv[3:split]
said: dict[str, dict[str, str]] = {"a": {}, "b": {}, "c": {}}
cut: set[str] = set()
for spec in sys.argv[split + 1:]:
    name, path = spec.split("=", 1)
    judge, _, basis = name.partition(":")
    for pair, row in json.loads(Path(path).read_text(encoding="utf-8")).items():
        if basis == "cut" and pair not in cut:
            for other in said.values():          # the judges read the text as cut: verdicts on the whole text go
                other.pop(pair, None)
            cut.add(pair)
        if basis != "cut" and pair in cut:
            continue
        said[judge][pair] = row["verdict"]

if os.environ.get("ALSO_CUT"):          # fires whose only verdicts are on the text as cut: said so in the record
    cut.update(json.loads(Path(os.environ["ALSO_CUT"]).read_text(encoding="utf-8")))

def settle(pair: str) -> str:
    a, b, c = (said[judge].get(pair) for judge in "abc")
    if a is None or b is None:
        return "unjudged"
    if a == b and a in ("right", "wrong"):
        return a
    other = {"right": "wrong", "wrong": "right"}
    if c in other and c in (a, b) and other[c] not in (a, b):
        return c
    return "aside"


pairs: dict[str, dict] = {}
for path in pair_files:
    for row in map(json.loads, open(path, encoding="utf-8")):
        pairs.setdefault(row["pair"], row)
labels: dict[str, dict[str, list]] = {}
counts = Counter()
for pair, row in pairs.items():
    if row["set"] not in SETS:
        continue
    verdict = settle(pair)
    counts[verdict] += 1
    if verdict == "unjudged":
        raise SystemExit(f"{pair}: a fire on a training table that no two judges have read ({row['property']})")
    labels.setdefault(row["text"], {"right": [], "wrong": [], "aside": []})[verdict].append(row["property"])
lines = []
for row in map(json.loads, open(texts_path, encoding="utf-8")):
    if row["set"] not in SETS:
        continue
    found = labels.get(row["text"], {"right": [], "wrong": [], "aside": []})
    lines.append({"set": row["set"], "book": row["book"], "table": row["table"], "column": row["column"], "kind": row["kind"],
                  "text_sha256": hashlib.sha256(row["text"].encode("utf-8")).hexdigest(),
                  "right": sorted(found["right"]), "wrong": sorted(found["wrong"]), "aside": sorted(found["aside"])})
lines.sort(key=lambda line: (line["set"], line["book"], line["table"], line["kind"], line["column"], line["text_sha256"]))
with open(out_path, "w", encoding="utf-8", newline="\n") as target:
    for line in lines:
        target.write(json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n")
record = os.environ.get("RECORD")
if record:      # every judge's verdict on every fire, by the text's hash: what the fixture's labels were settled from
    with open(record, "w", encoding="utf-8", newline="\n") as target:
        for pair, row in sorted(pairs.items()):
            if row["set"] not in SETS:
                continue
            line = {"pair": pair, "set": row["set"], "book": row["book"], "table": row["table"], "column": row["column"], "kind": row["kind"],
                    "text_sha256": hashlib.sha256(row["text"].encode("utf-8")).hexdigest(), "property": row["property"],
                    **{f"judge_{judge}": said[judge][pair] for judge in "abc" if pair in said[judge]},
                    "read_as_cut": pair in cut, "label": settle(pair)}
            target.write(json.dumps(line, ensure_ascii=False) + "\n")
print({"texts": len(lines), "tables": len({(line["set"], line["book"], line["table"]) for line in lines}), **dict(counts),
       "judged as cut": sum(1 for pair in pairs if pair in cut and pairs[pair]["set"] in SETS),
       "texts by set": {name: sum(1 for line in lines if line["set"] == name) for name in SETS}})
