"""Reviewer inputs for the messy dev set and the demo gate: data copied out, questions without expected answers.
Written to a folder outside the repository.
usage (repository root): python -X utf8 regress/sets/reviews/2026-11-28/scripts/prep_messy_demo.py OUT_DIR"""
import csv
import json
import shutil
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))     # the repository root
from regress import messy_cases, messy_workbooks  # noqa: E402

REPO = Path(__file__).resolve().parents[5]
OUT = Path(sys.argv[1])

# ---- messy: each dev workbook as CSV files, the dev questions by index
messy = OUT / "messy"
(messy / "workbooks").mkdir(parents=True, exist_ok=True)
cases = messy_cases.cases()
questions = [{"id": f"messy{at}", "workbook": case.workbook, "question": case.question} for at, case in enumerate(cases) if case.split == "dev"]
for name in sorted({item["workbook"] for item in questions}):
    folder = messy / "workbooks" / name
    folder.mkdir(exist_ok=True)
    for tab in messy_workbooks.workbook(name):
        with open(folder / f"{tab['name']}.csv", "w", encoding="utf-8", newline="") as sink:
            writer = csv.writer(sink)
            writer.writerow(tab["columns"])
            writer.writerows(tab["rows"])
order = sorted({item["workbook"] for item in questions})
halves = [order[0::2], order[1::2]]
for k, names in enumerate(halves):
    items = [{**item, "folder": str((messy / "workbooks" / item["workbook"]).resolve())} for item in questions if item["workbook"] in names]
    (messy / f"group_{k}.json").write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    print(f"messy group {k}: {names} {len(items)} questions")

# ---- demo: each dataset's data files copied, its prompt and follow-ups in order without their expected values
demo = OUT / "demo"
(demo / "datasets").mkdir(parents=True, exist_ok=True)
source = REPO / "web" / "public" / "dataset"
sets = sorted(path.name for path in source.iterdir() if path.is_dir())
listing = []
for name in sets:
    folder = demo / "datasets" / name
    folder.mkdir(exist_ok=True)
    files = []
    for path in sorted((source / name).iterdir()):
        if path.suffix.lower() in (".csv", ".xlsx", ".xls"):
            shutil.copyfile(path, folder / path.name)
            files.append(path.name)
    asked = [{"n": 0, "chat": False, "question": (source / name / "prompt.txt").read_text(encoding="utf-8").strip()}]
    for line in (source / name / "eval.txt").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            question = line.split("=>", 1)[0].strip()
            chat = question.lower().startswith("chat:")
            asked.append({"n": len(asked), "chat": chat, "question": question[5:].strip() if chat else question})
    listing.append({"dataset": name, "folder": str(folder.resolve()), "files": files, "conversation": asked})
for k in range(2):
    part = listing[k::2]
    (demo / f"group_{k}.json").write_text(json.dumps(part, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    print(f"demo group {k}: {len(part)} datasets, {sum(len(item['conversation']) for item in part)} questions")

# ---- the exchange rates the demo's request databases held on 2026-11-18 (ECB), each currency to a few targets
con = sqlite3.connect(REPO / "regress" / "sets" / "demo_maps" / "customer-orders.kb.sqlite")
columns = [row[1] for row in con.execute('pragma table_info("exchange_rate")')]
targets = [c for c in columns if c.startswith("rate_to_") and c[8:] in ("usd", "eur", "gbp", "jpy", "inr", "chf", "cad", "aud")]
latest = con.execute('select max("date") from exchange_rate').fetchone()[0]
rates = {}
for row in con.execute(f'select currency_code, {", ".join(targets)} from exchange_rate where "date" = ?', (latest,)):
    rates[row[0]] = {t[8:].upper(): (float(v) if v is not None else None) for t, v in zip(targets, row[1:])}
(demo / "rates.json").write_text(json.dumps({"as_of": latest, "source": "ECB euro foreign exchange reference rates, as held by the demo's request databases", "rates": rates}, indent=1), encoding="utf-8", newline="\n")
print("rates as of", latest, len(rates), "currencies; USD ->", rates.get("USD"))
