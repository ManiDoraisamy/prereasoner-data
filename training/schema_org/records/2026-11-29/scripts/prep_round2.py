"""The fires on the training tables that nobody has judged, as the judges read them: the text the encoder reads (cut at
its 128 tokens when longer), the property and its definition, in chunks.
usage (the clean checkout as cwd): <.venv python> -X utf8 prep_round2.py FIRES_DIR OUT_DIR CHUNK JUDGED.json [JUDGED.json ...]"""
import json
import os
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, os.getcwd())

from transformers import AutoTokenizer  # noqa: E402

from engine.model_revisions import QWEN_MODEL_ID, QWEN_REVISION  # noqa: E402

fires, out, chunk = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
judged = set()
for path in sys.argv[4:]:
    judged.update(json.loads(Path(path).read_text(encoding="utf-8")))
tok = AutoTokenizer.from_pretrained(QWEN_MODEL_ID, revision=QWEN_REVISION)
definitions = {json.loads(line)["pair"]: json.loads(line)["definition"] for line in (fires / "to_judge.jsonl").open(encoding="utf-8")}
rows, counts = [], Counter()
for row in map(json.loads, (fires / "pairs.jsonl").open(encoding="utf-8")):
    if row["set"] != "wtq-train":
        counts["not a WikiTableQuestions training table"] += 1
        continue
    if row["pair"] in judged:
        counts["judged already"] += 1
        continue
    ids = tok(row["text"], truncation=True, max_length=128)["input_ids"]
    whole = len(tok(row["text"], truncation=False)["input_ids"]) <= 128
    counts["to judge" if whole else "to judge, cut at the encoder's window"] += 1
    counts["fired by " + "+".join(sorted(row["fired_by"]))] += 1
    rows.append({"pair": row["pair"], "text": row["text"] if whole else tok.decode(ids), "property": row["property"],
                 "definition": definitions[row["pair"]]})
rows.sort(key=lambda row: row["pair"])
out.mkdir(parents=True, exist_ok=True)
for start in range(0, len(rows), chunk):
    with (out / f"chunk_{start // chunk + 1:02d}.jsonl").open("w", encoding="utf-8", newline="\n") as target:
        for row in rows[start:start + chunk]:
            target.write(json.dumps(row, ensure_ascii=False) + "\n")
print(dict(counts), "| chunks", -(-len(rows) // chunk))
