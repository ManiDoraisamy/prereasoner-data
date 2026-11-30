"""Lay out a judging round: the rows to judge in chunks, and one prompt a judge and chunk made from the brief.

Rows come from a to-judge file of {pair, text, property, definition}; a text longer than the encoder's 128 tokens is
written as cut there (the pairs so cut are listed in OUT_DIR/cut_pairs.json).

usage (the clean checkout as cwd): <.venv python> -X utf8 lay_out.py OUT_DIR CHUNK JUDGES TO_JUDGE.jsonl [TO_JUDGE.jsonl ...]
  JUDGES: letters, e.g. ab"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.getcwd())

from transformers import AutoTokenizer  # noqa: E402

from engine.model_revisions import QWEN_MODEL_ID, QWEN_REVISION  # noqa: E402

out, chunk, judges = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
brief = Path("regress/sets/schema_columns/judge_brief.md").read_text(encoding="utf-8")
tok = AutoTokenizer.from_pretrained(QWEN_MODEL_ID, revision=QWEN_REVISION)
rows, cut, seen = [], [], set()
for path in sys.argv[4:]:
    for row in map(json.loads, Path(path).open(encoding="utf-8")):
        if row["pair"] in seen:
            continue
        seen.add(row["pair"])
        ids = tok(row["text"], truncation=True, max_length=128)["input_ids"]
        whole = len(tok(row["text"], truncation=False)["input_ids"]) <= 128
        if not whole:
            cut.append(row["pair"])
        rows.append({"pair": row["pair"], "text": row["text"] if whole else tok.decode(ids), "property": row["property"],
                     "definition": row["definition"]})
rows.sort(key=lambda row: row["pair"])
out.mkdir(parents=True, exist_ok=True)
(out / "cut_pairs.json").write_text(json.dumps(sorted(cut)), encoding="utf-8")
count = -(-len(rows) // chunk)
for at in range(count):
    part = rows[at * chunk:(at + 1) * chunk]
    name = f"{at + 1:02d}"
    with (out / f"chunk_{name}.jsonl").open("w", encoding="utf-8", newline="\n") as target:
        for row in part:
            target.write(json.dumps(row, ensure_ascii=False) + "\n")
    for judge in judges:
        prompt = (brief.replace("{IN_FILE}", (out / f"chunk_{name}.jsonl").as_posix())
                  .replace("{OUT_FILE}", (out / f"judge_{judge}_{name}.json").as_posix())
                  .replace("Every pair in the input must be in the output.",
                           f"Every pair in the input must be in the output (there are {len(part)})."))
        (out / f"prompt_{judge}_{name}.md").write_text(prompt, encoding="utf-8", newline="\n")
print(len(rows), "pairs in", count, "chunks;", len(cut), "texts cut at the encoder's window")
