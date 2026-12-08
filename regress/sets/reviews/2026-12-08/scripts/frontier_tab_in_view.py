"""Read-only audit: run_public.run_frontier / run_reader build a workbook's tables once, from its FIRST question
(raw_tables(group[0])), so under the sidebar's payload (the tab in view first, eight tabs at most) a later question
written on a tab outside those eight is asked of tables that do not hold its tab. The engine's served run rebuilds the
tables per (workbook, tab in view). Count the fresh dev questions (FD- only) this touches, and what the models did."""
import pathlib
import collections
import gzip
import json
import zipfile
import re

ROOT = str(pathlib.Path(__file__).resolve().parents[5])
SIDEBAR_TABS = 8

questions = []
with open(ROOT + "/regress/sets/fresh_dev/questions.jsonl", encoding="utf-8") as source:
    for line in source:
        questions.append(json.loads(line))
left_out = {name.split("/")[-1] for name in json.load(open(ROOT + "/regress/sets/fresh_dev/work/same_publication_as_frozen.json", encoding="utf-8"))["files"]}
questions = [q for q in questions if q["workbook_file"].split("/")[-1] not in left_out]
print("fresh dev questions loaded:", len(questions))


def sheet_names(path: str) -> list[str]:
    """Worksheet names in workbook order, from xl/workbook.xml (no cell is read)."""
    with zipfile.ZipFile(path) as packed:
        text = packed.read("xl/workbook.xml").decode("utf-8", errors="replace")
    names = re.findall(r"<(?:\w+:)?sheet\b[^>]*?\bname=\"([^\"]*)\"", text)
    import html
    return [html.unescape(name) for name in names]


books = collections.OrderedDict()
for q in questions:
    books.setdefault(q["workbook_file"], []).append(q)

touched, many = [], 0
for book, items in books.items():
    path = ROOT + "/regress/sets/fresh_dev/" + book
    if not path.lower().endswith(".xlsx"):
        continue
    try:
        names = sheet_names(path)
    except Exception as error:
        print("unread", book, type(error).__name__)
        continue
    if len(names) <= SIDEBAR_TABS:
        continue
    many += 1
    first = items[0]
    in_view = first.get("sheet") or ""
    sent = sorted(names, key=lambda name: name != in_view)[:SIDEBAR_TABS]     # an upper bound: empty tabs are dropped before the cut
    for q in items:
        if (q.get("sheet") or "") not in sent:
            touched.append((q["id"], book.split("/")[-1], q.get("sheet"), len(names)))

print(f"xlsx workbooks of more than {SIDEBAR_TABS} worksheets: {many}; their questions: {sum(len(items) for book, items in books.items() if book.lower().endswith('.xlsx') and len(sheet_names(ROOT + '/regress/sets/fresh_dev/' + book)) > SIDEBAR_TABS)}")
print("questions written on a tab the first question's eight do not hold:", len(touched))
by_book = collections.Counter(book for _id, book, _sheet, _n in touched)
for book, n in by_book.most_common():
    print(f"   {n:3}  {book}")

ids = {"fd/" + key for key, *_ in touched}
RECORDS = ROOT + "/regress/sets/public/records"
for label, run, name in (("neon-sql", "2026-11-30-r3", "neon"), ("opus-sql", "2026-11-29-alone", "opus"), ("opus-answer", "2026-11-30-answer", "opus-answer"),
                         ("haiku-sql", "2026-11-30-haiku", "haiku"), ("haiku-answer", "2026-11-30-haiku", "haiku-answer")):
    with gzip.open(f"{RECORDS}/{run}/freshdev/{name}.jsonl.gz", "rt", encoding="utf-8") as source:
        rows = {row["id"]: row for row in map(json.loads, filter(str.strip, source))}
    mine = [rows[key] for key in ids if key in rows]
    rest = [row for key, row in rows.items() if key not in ids]
    print(f"{label:13} touched questions read {len(mine):3}: {dict(collections.Counter(r.get('outcome') for r in mine))}; the other {len(rest)}: right {sum(bool(r.get('right')) for r in rest)} ({100 * sum(bool(r.get('right')) for r in rest) / max(1, len(rest)):.1f}%)")

# the engine as served on the same questions (the sidebar's payload, its own tab in view per question)
with gzip.open(ROOT + "/regress/sets/dev_decisions/served_runs/2026-12-05-land4/freshdev.served.jsonl.gz", "rt", encoding="utf-8") as source:
    served = {row["id"]: row for row in map(json.loads, filter(str.strip, source))}
mine = [served[key] for key in ids if key in served]
print(f"engine served (land4) on the touched questions: {len(mine)} read, first right {sum(bool(r['first_right']) for r in mine)}, final right {sum(bool(r['final_right']) for r in mine)}")
print("touched ids:", " ".join(sorted(key for key, *_ in touched)))
