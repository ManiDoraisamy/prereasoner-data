"""The third corpus of training.keys: real workbooks as a client sends them.

Each workbook is read as the web upload sends it (one table a worksheet, through the browser's importer,
regress/upload_sheets.js, then engine/server.py sheet_table), sampled from the Enron-derived workbooks (the archive's
group ``enron-derived``: ``enron_corpus/files``). A workbook declares no key: its true keys are the pairs both judges
call real (data/inputs/judge), as for the undeclared pairs of the databases.

Why: Spider's and BIRD's databases hold almost no two tables that are views of the same records (a year's tab beside
another year's, the same rows broken down another way, totals by a coarser key: 60 of their 7,034 table pairs). A
workbook's tabs are mostly that. The head fitted on the databases alone held such pairs keys on the fresh dev
workbooks, and the Decisions API took the ones it was asked about: a count column of one tab against the same count
in another, a site code of 2006 against 2010's (2026-12-04).

A workbook is kept when the importer reads two tables or more of it with a header and a row each; each table is cut
to its first ROWS rows and a workbook to its first TABLES tables, as a database's tables are cut to 2,000 rows. A cell
is kept as the server read it: a number is a Decimal there, written {"$decimal": "1.50"} in the file and read back so
(training/keys/features.py databases).

``--test`` writes the test workbooks instead (data/inputs/freshdev_sheets.json.gz, TESTS in training/keys/features.py):
the fresh dev set's workbooks of two tables or more, as the web upload sends them (regress/run_dev_decisions.py
tables_of). No fit reads them; their judged pairs are what a head is scored on beside the held-out halves.

usage: python -m training.keys.sheets [--every 25]        (writes data/inputs/sheets_train.json.gz)
       python -m training.keys.sheets --test              (writes data/inputs/freshdev_sheets.json.gz)"""
from __future__ import annotations

import argparse
import decimal
import gzip
import hashlib
import json
import sys
import time
from pathlib import Path

from training.archive import archived
from training.keys.features import CORPORA, INPUTS, TESTS

ROWS = 2000
TABLES = 12
SUFFIXES = (".xlsx", ".xls", ".xlsm")


def sampled(folder: Path, every: int) -> list[Path]:
    """The workbook files whose name's sha256 is a multiple of ``every``, by name."""
    return [path for path in sorted(folder.iterdir()) if path.suffix.lower() in SUFFIXES
            and int(hashlib.sha256(path.name.encode()).hexdigest(), 16) % every == 0]


def sent(path: Path) -> list[dict] | None:
    """The tables the web upload sends for the workbook file, or None where the importer refuses or cannot read it."""
    from engine.server import sheet_table
    from engine.tables import canonical_table_name
    from regress.run_dev_decisions import UploadRefused, _imported
    try:
        sheets = _imported("file", str(path))
    except (UploadRefused, RuntimeError, json.JSONDecodeError, OSError):
        return None
    tables = []
    for index, (name, text, record) in enumerate(sheets):
        try:
            table = sheet_table({"name": canonical_table_name(name, index), "data": text, "import": record})
        except Exception:     # noqa: BLE001 - a sheet the server would refuse is no table of the corpus
            continue
        if table["columns"] and table["rows"]:
            tables.append({"name": table["name"], "columns": [str(column) for column in table["columns"]],
                           "rows": [list(row) for row in table["rows"][:ROWS]]})
    return tables[:TABLES]


def written(value):
    """A cell json cannot write: a number as the server holds it, by its digits."""
    if isinstance(value, decimal.Decimal):
        return {"$decimal": str(value)}
    raise TypeError(f"a cell of type {type(value).__name__}")


def test_workbooks() -> list[dict]:
    """The fresh dev set's workbooks of two tables or more, as the web upload sends them."""
    from regress import run_dev_decisions as dev
    books, out = {}, []
    for item in dev.items_of("freshdev", None):
        books.setdefault(item.book, item)
    for book, item in books.items():
        tables = [{"name": table["name"], "columns": [str(column) for column in table["columns"]], "rows": [list(row) for row in table["rows"][:ROWS]]}
                  for table in dev.tables_of(item, upload="file") if table["columns"] and table["rows"]]
        if len(tables) >= 2:
            out.append({"db": Path(str(book)).name, "tables": tables[:TABLES], "keys": []})
    return out


def main(argv=None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--every", type=int, default=25)
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args(argv)
    if args.test:
        out = test_workbooks()
        with gzip.open(INPUTS / TESTS["freshdev"], "wt", encoding="utf-8") as target:
            json.dump(out, target, ensure_ascii=False, default=written)
        print(f"done: {len(out)} workbooks, {sum(len(db['tables']) for db in out)} tables", file=sys.stderr)
        return
    folder = Path(archived("enron_corpus/files/"))
    out, read, started = [], 0, time.time()
    for path in sampled(folder, args.every):
        read += 1
        tables = sent(path)
        if tables is None or len(tables) < 2:
            continue
        out.append({"db": path.name, "tables": tables, "keys": []})
        if len(out) % 25 == 0:
            print(f"{read} files read, {len(out)} workbooks of two tables or more, {time.time() - started:.0f} s", flush=True)
    INPUTS.mkdir(parents=True, exist_ok=True)
    with gzip.open(INPUTS / CORPORA["sheets"], "wt", encoding="utf-8") as target:
        json.dump(out, target, ensure_ascii=False, default=written)
    print(f"done: {read} files read, {len(out)} workbooks, {sum(len(db['tables']) for db in out)} tables", file=sys.stderr)


if __name__ == "__main__":
    main()
