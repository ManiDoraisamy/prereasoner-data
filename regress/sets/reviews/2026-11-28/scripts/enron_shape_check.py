"""A local, model-free look at the markup's header labels: for a seeded draw of marked-up train tabs, does each line the
markup calls a header have a header's shape (mostly words, over a body of lines that fill its columns)? Prints counts
only: no file name, no tab name, no cell text.
The corpus files, the draw and the journal are in the archive (training/archive.json), not in this repository.
usage: python -I -X utf8 regress/sets/reviews/2026-11-28/scripts/enron_shape_check.py FILES_DIR DRAW.json JOURNAL.jsonl N SEED OUT.json"""
import json
import random
import site
import sys
from pathlib import Path

sys.path.append(site.getusersitepackages())     # -I leaves the user site off the path; openpyxl may live there
sys.path.insert(0, str(Path(__file__).resolve().parents[5]))     # the repository root
from engine.sheet.xlsx_reader import read_workbook  # noqa: E402

files, draw_path, journal_path, n, seed, out = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5]), sys.argv[6]
draw = {d["id"]: d for d in json.load(open(draw_path, encoding="utf-8"))["tabs"] if d["source"] == "draw"}
replies = {}
for line in open(journal_path, encoding="utf-8"):
    record = json.loads(line)
    if record.get("reply") is not None and record["id"] in draw:
        replies[record["id"]] = record["reply"]
ids = random.Random(seed).sample(sorted(replies), n)


def is_figure(value):
    """A number that is no year and no small count of an hour or a month: what a record holds and a header seldom does."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return not (float(value).is_integer() and (1900 <= value <= 2100 or 0 <= value <= 31))


tally = dict(tabs=0, unread=0, tabs_without_header=0, header_lines=0, missing_line=0, single_cell=0, words_two_thirds=0, figures_majority=0,
             body_below=0, last_line=0, blocks=0, block_lines_apart=0, other_lines=0, other_lines_wordy_over_body=0)
per_tab = []
for tab_id in ids:
    d, reply = draw[tab_id], replies[tab_id]
    try:
        raw = read_workbook(files + "/" + d["file"])
    except Exception:      # noqa: BLE001
        tally["unread"] += 1
        continue
    tab = next((t for t in raw["tabs"] if t["name"] == d["tab"]), None)
    if tab is None or not tab.get("rows"):
        tally["unread"] += 1
        continue
    tally["tabs"] += 1
    rows = {r: [(c, v) for c, v in enumerate(row) if v not in ("", None)] for r, row in enumerate(tab["rows"], 1)}
    filled = sorted(r for r, cells in rows.items() if cells)
    shown = set(d["shown"])
    unsure = set(reply.get("unsure") or [])
    blocks = [[r for r in block if r in shown and r not in unsure] for block in reply.get("blocks") or []]
    blocks = [block for block in blocks if block]
    heads = {r for block in blocks for r in block}
    tally["blocks"] += len(blocks)
    tally["block_lines_apart"] += sum(1 for block in blocks if any(b - a > 3 for a, b in zip(block, block[1:])))
    if not heads:
        tally["tabs_without_header"] += 1

    def shape(r):
        cells = rows.get(r) or []
        words = sum(isinstance(v, str) for _, v in cells)
        figures = sum(is_figure(v) for _, v in cells)
        columns = {c for c, _ in cells}
        below = [x for x in filled if x > r and x not in heads][:5]
        body = any(len(columns & {c for c, _ in rows[x]}) >= max(1, min(2, len(columns))) for x in below)
        return len(cells), words, figures, body

    bad = 0
    for r in sorted(heads):
        count, words, figures, body = shape(r)
        tally["header_lines"] += 1
        if count == 0:
            tally["missing_line"] += 1
            bad += 1
            continue
        tally["single_cell"] += count == 1
        tally["words_two_thirds"] += words * 3 >= count * 2
        tally["figures_majority"] += figures * 2 > count
        tally["body_below"] += body
        tally["last_line"] += r == filled[-1]
        bad += (figures * 2 > count) or not body
    for r in sorted(shown - heads - unsure):
        count, words, figures, body = shape(r)
        if count:
            tally["other_lines"] += 1
            tally["other_lines_wordy_over_body"] += count >= 3 and words == count and body
    per_tab.append({"header_lines": len(heads), "suspect": bad, "shown": len(shown)})
json.dump({"seed": seed, "drawn": n, "tally": tally, "per_tab": per_tab}, open(out, "w", encoding="utf-8"), indent=1)
print(json.dumps(tally, indent=1))
print("tabs with a suspect header line", sum(1 for t in per_tab if t["suspect"]), "of", len(per_tab))
