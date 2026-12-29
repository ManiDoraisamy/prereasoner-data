"""The dev replay: the Decisions path through the one own-data selection on the 1,819 dev questions (messy dev, the
WikiTableQuestions dev sample, DataBench dev, our fresh dev set, the tabs set, 134 questions each asked with one tab
of several open, and the dated set, 343 questions of which most say what day they are asked on; regress/eval_sets.py
loads them) and the demo gate's
91 questions, each held to its measured reference. No frozen set is read. One set more is answered only when it is
named (--sets freshmark): the mark's sample (regress/sets/fresh_mark, 246 questions on 46 public workbooks no rule was
written from), whole files as fresh dev's. It is walled: held to no reference, so that no change has a difference on
it to explain; its run prints counts alone, never a line for a question; its records (the run's own file, each
decision with its facts, as a dev set's) are read by programs, for the mark's fit and for totals, and neither they
nor its questions are opened for development.

Every question runs through engine/tables.py TableQuery.select_query (no active sheet) on the request tables of its
workbook, each table's grid the tab its loader built; engine.llm.DECISIONS_TRANSPORT is replaced by a replay of the
recorded answers (regress/sets/calls, keyed by engine.llm.decision_hash): offline runs also require cached text vectors (see docs/TESTING.md). A
body the store does not hold is a miss, its body written to <out>/misses/<hash>.json for a diff. Each question is then
compared with its set's reference (regress/sets/dev_decisions/reference/<set>.jsonl.gz, the last kept measurement of
every question): the listed answers (answer hashes, in order), their grades, the choice probabilities, the served
label, any error and, on the demo set, the currency the convert question chose.

A record says what was served and what the mark read of it (2026-12-25): ``list``, the list the answer was chosen from
(engine/program/answer.py: stock, late or kinds), its ``form`` and ``shape`` (engine/program/language.py), and
``decided``, every list the choice was asked on with its decision, its pick's grade and the facts the mark read
(decided_rows), which the mark formula is fitted on (training/marks/fit.py). The pick is run as a served request runs
it, both deterministic emitters in exact decimals, beside the rows the choice read on SQLite's floats
(``as_served``, served_answer): another answer than the choice read is graded as the person gets it and is a mismatch.
Each set's summary counts every mark's answers by the list that served, and the answers the run gives unmarked that
its reference did not, with how many of them are wrong (gate's ``added``); on a set the mark formula is fitted on, a
run that adds such answers is kept only under a formula fitted on its own decisions (refit_owed).

A workbook's questions share one request database (engine/prepared.py scratch_database), as a conversation's turns
share a prepared workbook. The stock reader keeps the vectors of the texts it read before, and a batch's padding can
move a vector in its last bits, so a run keeps the reference's history by its order, at --threads 4: --sets wtq and
--sets messy,freshdev and --sets databench, one process each (and --sets demo). Results:
regress/results/dev_decisions/<tag>/<set>.jsonl and summary_<sets>.json.

A kept change is measured with --record (a body the store lacks is sent to the Decisions API, with the deployment's
GOOGLE_API_KEY, and kept in regress/sets/calls/<date>-<tag>-<sets>-<pid>.jsonl, one batch per process) and --keep (the run's records become the sets'
references); then python -m regress.eval_sets pack compresses the new calls, and the references and calls are
committed with the change.

--sets demo is the demo gate (tests/test_datasets.py: each dataset's prompt and its standalone eval.txt follow-ups),
graded on rows: each question is a served request's own-data selection, on its own request database with the world
layer's links registered (engine/knowledge_bridges.py link_request), so it reads the live knowledgebase. --demo-maps
reads each dataset instead on the request database production built for it on 2026-11-18 (regress/sets/demo_maps),
with the links recorded there: the reference's inputs, so the knowledgebase's changes since do not enter.

--upload is a new measurement, not parity: each workbook as a client sends it to the engine. The web app, the Sheets
sidebar and the Excel task pane do not send the sheet: the browser's importer (web/public/lib/workbook-import.js)
makes one flat CSV of each worksheet (it picks the header line, drops the lines over it, sets printed totals apart)
and the engine reads that (engine/server.py sheet_table). So a government workbook goes through that importer
(regress/upload_sheets.js, the upload worker itself), messy's cells through it as a live host's grids, and a CSV
file as its text; a workbook the importer refuses (more than eight worksheets) is an error, as the person uploading
it meets one. --upload sidebar reads a workbook file as the Google Sheets sidebar does instead: the tab in view (the
tab the question was written on) first and as many tabs as one read holds, eight, with no workbook refused. Its
bodies differ, so it needs --record. The other runs give the sheet compiler every tab whole, with
its formulas and styles (engine/sheet/xlsx_reader.py): what the compiler was built to read, and no client sends yet.
--unstyled is that whole sheet with no row styles: what a client that parses the file could send today.

An answer's label is its mark as served, the choice's own (engine/program/closed.py choose_answer): right or wrong,
flagged when it is served likely wrong, asked when it is served very likely wrong. Until 2026-11-27 a second judge
(Gemini 4 Neon) also set the mark; its recorded answers (regress/sets/judge_calls) belong to the references kept
before then.

--retry measures serving's retry (engine/retry.py): each question whose answer is most likely wrong (closed.ERRED) is
retried over its workbook's tables as TableQuery.serve retries it, and its rows are graded (right, wrong, the sheet
cannot answer it, or the retry failed); the retry model's answers are kept by body hash in regress/sets/retry_calls.

--served is a new measurement, not parity: each question through the served entry, as the engine's server serves it
(engine/knowledge.py KnowledgeReasoner.serve inside an analysis execution context on its own request database,
regress/live_schema.py served: the request's links read from the live knowledgebase, the world and compose routes,
the calculation gate, then the own-data selection), and then the retry its mark owes (KnowledgeReasoner.settled), as
a chat client asks it. It needs a live Postgres (KB_PG_*), sends the bodies the store lacks (it implies --record, and
keeps the retry's answers as --retry does), and reports, per set, what the person gets (an answer, a question back,
a request for the question's parts, an error), how many are right before and after the retry, and each question
the served entry loses or gains against the reference's always-answering pick. The models are warmed first as an
instance warms them, and each answer is timed as the server times a request: its [timing] line printed, its phases kept
in the record's timing. Its records are
<out>/<set>.served.jsonl; --keep writes them to regress/sets/dev_decisions/served/<set>.jsonl.gz.
An answer served likely wrong offers a Retry: a served record also holds what a click on it gives (clicked,
clicked_right), and the run's counts the set with every such answer clicked (clicked_right).

usage: python -X utf8 -m regress.run_dev_decisions [--sets messy,freshdev] [--limit N] [--tag NAME] [--threads 4] [--resume]
                                                   [--record] [--keep [--gate RECORD]] [--upload [web|sidebar] | --unstyled] [--sets demo [--demo-maps [DIR]]] [--retry]
       --keep on engine files the set's reference was not kept on (its folder's kept.json), committed or not, needs
       --gate: the keep gate's record (regress/run_public.py --gate) for these very files with a verdict that keeps
       them, which kept.json then names. --keep measures a whole set: no --limit, --ids or --resume, and never a set of
       no question. These sets are kept at parity; they decide no keep. A replay without --record never calls a model:
       a body the recorded answers lack, the retry's too, is a miss; --resume asks every miss and error again.
                                                   [--served]
       python -X utf8 -m regress.run_dev_decisions --sets freshmark [--record] [--tag NAME] [--limit N] [--resume]
       the mark's sample, counts alone: no --keep, --ids, --stages or --served.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import gzip
import json
import math
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import contextlib
import csv
import functools
import hashlib
import io
import re
import shutil
import sqlite3
import subprocess
import tempfile

import engine.llm as llm
import engine.sheet
from engine.prepared import link_tables, scratch_database
from engine.program.answer import ANSWERED, ERRED, WARNED
from engine.program.closed import answer_key
from engine.program.language import form_of, shape_of
from engine.tables import LIKELY_WRONG, TableQuery, level_of, normalize_tables
from regress import eval_sets

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = eval_sets.SETS / "dev_decisions" / "reference"
SERVED = eval_sets.SETS / "dev_decisions" / "served"
# --served --upload --keep: the served records as a client sends each workbook, by the client (web, sidebar)
SERVED_UPLOAD = {way: eval_sets.SETS / "dev_decisions" / f"served_upload_{way}" for way in ("web", "sidebar")}
DEMO_MAPS = eval_sets.SETS / "demo_maps"
RETRY_CALLS = eval_sets.SETS / "retry_calls"
SETS = ("messy", "wtq", "databench", "freshdev", "tabs", "dated", "demo")
# The mark's sample (regress/sets/fresh_mark): answered only when named, and held to no reference, so that no change
# has a difference on it to explain and nothing leads anyone to its questions. Its run prints counts alone.
WALLED = ("freshmark",)
# The fields of a record that the reference keeps (its timing and comparison are the run's own)
KEPT = ("id", "set", "kind", "label", "mark", "listed", "listed_answer", "listed_right", "choose_p", "pick", "read_as", "error", "miss", "convert_to", "calls", "level",
        "list", "form", "shape", "decided", "stood", "as_served", "served_right")
UNMARKED = ("likely_correct", "very_likely_correct")     # the marks an answer is given under with no warning (engine/tables.py level_of)
# The fields of a served record that are kept (--served --keep)
SERVED_KEPT = ("id", "set", "route", "level", "confidence", "first", "first_right", "first_by_key", "final", "final_right", "final_by_key", "final_route", "retried",
               "yes_no", "first_rows", "final_rows", "read_as", "why", "calls", "clicked", "clicked_right", "clicked_rows")
SERVED_ROWS, SERVED_CELLS, SERVED_CHARS = 5, 6, 80     # the answer's first rows a served record keeps: enough to re-grade it without a replay
DEMO_AS_OF = "2026-11-18"
# SQLite adds SUM, TOTAL and AVG with compensation from 3.43 (production's engine image: Python 3.11.16, SQLite 3.46.1,
# Cloud Build e7874076 on 2026-12-21; the recordings: SQLite 3.50.4). An older SQLite adds left to right, so a sum the
# readings list prints other last digits (FD-0054: 99753.95969969996 for 99753.9596997), its request body changes and the
# recorded answer misses: 188 of the 206 misses on messy, WTQ and fresh dev of a checkout on Python 3.11.0's Windows
# build (SQLite 3.38.4) on 2026-12-21.
COMPENSATED_SUM = (3, 43, 0)
CENT = 0.01                 # run_connected.py: a scalar within one cent, a row's cells to the cent


class ReplayMiss(RuntimeError):
    """A request body the recorded answers do not hold."""


class Replay:
    """engine.llm's Decisions transport over the recorded answers (eval_sets.CallStore), by body hash. Without ``record``
    it never calls the API; with it, a body the store lacks is sent through engine.llm's own transport and its answer
    kept in this run's batch, so the run can be replayed."""

    def __init__(self, store: eval_sets.CallStore, misses: Path, record: bool = False):
        self.store, self.misses, self.record = store, misses, record
        self.send = llm.DECISIONS_TRANSPORT
        self.used: list[str] = []

    def __call__(self, payload: bytes) -> dict:
        digest = llm.decision_hash(payload)
        held = self.store.get(digest)
        if held is None and self.record:
            answer = self.send(payload)
            held = {"answers": answer["answers"], "tokens": answer["tokens"]}
            self.store.keep(digest, held)
        if held is None:
            self.misses.mkdir(parents=True, exist_ok=True)
            (self.misses / f"{digest}.json").write_bytes(payload)
            raise ReplayMiss(digest)
        self.used.append(digest)
        return {"answers": held["answers"], "tokens": held["tokens"]}


class QueryReplay:
    """engine.llm's retry transport (QUERY_TRANSPORT) over the recorded retry answers by body hash. Without ``record``
    it never calls the retry model: a body the store lacks is a miss (ReplayMiss, the body kept in ``misses``), as the
    Decisions replay's is; with it, the body is sent and its answer kept. Before (2026-12-15) a replay without --record
    sent such a body and kept its answer. ``tokens`` sums the input and output tokens sent anew."""

    def __init__(self, store: eval_sets.CallStore, misses: Path | None = None, record: bool = False):
        self.store, self.send, self.misses, self.record = store, llm.QUERY_TRANSPORT, misses, record
        self.tokens = [0, 0]

    def __call__(self, payload: bytes) -> dict:
        digest = llm.decision_hash(payload)
        held = self.store.get(digest)
        if held is None and not self.record:
            if self.misses is not None:
                self.misses.mkdir(parents=True, exist_ok=True)
                (self.misses / f"{digest}.json").write_bytes(payload)
            raise ReplayMiss(digest)
        if held is None:
            held = self.send(payload)
            usage = held.get("usage") or {}
            self.tokens[0] += int(usage.get("promptTokenCount") or 0)
            self.tokens[1] += int(usage.get("candidatesTokenCount") or 0) + int(usage.get("thoughtsTokenCount") or 0)
            self.store.keep(digest, held)
        return held


def retry_outcome(item, retried) -> str:
    """What a retry came to, by what it does to the answer in serving (engine/retry.py Retried.becomes): right or wrong where
    its rows take the answer's place, unanswerable where its word that the sheet cannot answer does, failed where the
    answer stays (it found no value, or no query ran)."""
    from engine.retry import STANDS_IN, WITHDRAWS

    if retried.becomes == STANDS_IN:
        return "right" if graded(item, retried.rows) else "wrong"
    return "unanswerable" if retried.becomes == WITHDRAWS else "failed"


def retry_row(planner, item, selection, in_view=None) -> dict:
    """Serving's retry of an erred question (engine/retry.py over the workbook its selection read and the tab in view, as
    TableQuery.retry_answer asks it), graded (retry_outcome)."""
    from engine.retry import retry, workbook_tables

    retried = retry(item.question, workbook_tables(selection.catalog), planner.guard, in_view)
    return {"outcome": retry_outcome(item, retried), "sql": retried.sql, "reason": retried.reason, "error": retried.error,
            "rows": [list(row) for row in retried.rows[:5]]}


class _Payload(Exception):
    """Raised in place of reading a workbook: the wire form a set's loader built."""

    def __init__(self, raw):
        super().__init__("payload")
        self.raw = raw


def _capture(raw):
    raise _Payload(raw)


@contextlib.contextmanager
def capturing():
    """Every loader reads its workbook through engine.sheet.workbook_from_json before it compiles it: while this holds,
    that raises the wire form instead. Messy's loader takes the function when its set loads, the others when an item
    loads, so both run under it."""
    held = engine.sheet.workbook_from_json
    engine.sheet.workbook_from_json = _capture
    try:
        yield
    finally:
        engine.sheet.workbook_from_json = held


def csv_text(rows) -> str:
    """A tab's cells as CSV text, each written as the loader read it (engine/sheet/xlsx_reader.py: a number, a date as its
    serial number, a text), an integral number without its ".0"."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    for row in rows:
        writer.writerow(["" if cell is None else str(int(cell)) if isinstance(cell, float) and cell.is_integer() else str(cell)
                         for cell in row])
    return out.getvalue()


# How each dev set's workbooks reach a client that uploads them (--upload): a workbook file, a live host's cells, a CSV.
# Two sets are sent so in every run: the tabs set, which asks each question with one tab open, as the sidebar alone names
# one, and the dated set, whose questions a caller of the API asks, with its tables as CSV text.
UPLOADS = {"freshdev": "file", "messy": "grids", "wtq": "csv", "databench": "csv", "tabs": "sidebar", "dated": "csv", "freshmark": "file"}
ALWAYS_SENT = ("tabs", "dated")
# --upload sidebar: a workbook file as the Google Sheets sidebar sends it, read by the add-on's own code
# (sheets-addon/Code.js, run by regress/upload_sheets.js): its visible tabs that hold rows, the tab in view first, as many
# as one read holds, a tab past the worksheet limits trimmed to its filled cells or left out, where the web upload
# refuses a workbook of more worksheets than that or with one too large. The tab in view is the one the question was
# written on, or is asked with (eval_sets.open_tab).
UPLOAD_JS = Path(__file__).with_name("upload_sheets.js")


def in_view(item, upload: str | None, tables) -> str | None:
    """The table of the tab a client names as in view for the item's question (the engine's active_sheet), as the
    product reads it: as the sidebar sends it, the tab the question was written on or is asked with (eval_sets.open_tab), which the
    Sheets sidebar sends as its active sheet and first (uploaded_tables "sidebar"), found among the sent ``tables`` as
    engine/server.py finds it (table_in_view). None for a client that names no tab (the web page's file upload,
    "file"; the CSV and grid uploads), for the workbook read whole, and for a set that records no tab (messy,
    WikiTableQuestions, DataBench, the demo): the engine then reads the first data table's tab as in view
    (closed.sheet_state), as it does for that client. A replay never states a tab the product would not (the Accuracy
    review, 2026-12-17). Before 2026-12-17 a served sidebar read named it only by sending that tab first:
    regress/live_schema.py served opened its request database with no active_sheet, and KnowledgeReasoner.serve's
    nested one kept it."""
    from engine.request_validation import table_in_view
    tab = eval_sets.open_tab(item) if upload == "sidebar" else ""
    return table_in_view(tables, tab) if tab else None


def workbook_key(item, upload: str | None):
    """What a replay holds a workbook's request tables by: the workbook, and under the sidebar's way the tab in view."""
    return (item.book, eval_sets.open_tab(item)) if upload == "sidebar" else item.book


class UploadRefused(RuntimeError):
    """The browser's importer refuses the workbook: what the person uploading it meets."""


@functools.lru_cache(maxsize=32)
def _imported(mode: str, source: str) -> tuple[tuple[str, str, dict | None], ...]:
    """(name, CSV text, import record) of each table the browser's importer makes of a workbook file or of a host's
    grids (regress/upload_sheets.js)."""
    done = subprocess.run(["node", str(UPLOAD_JS), mode, source], capture_output=True, text=True, encoding="utf-8", timeout=900)
    if done.returncode != 0 or not done.stdout.strip():
        raise RuntimeError(f"the importer did not run on {source}: {done.stderr.strip()[:300]}")
    result = json.loads(done.stdout)
    if not result.get("ok"):
        said = str(result.get("error"))
        raise UploadRefused((said[len(source) + 2:] if said.startswith(f"{source}: ") else said)[:300])
    return tuple((sheet["name"], sheet["csv"], sheet.get("import")) for sheet in result["sheets"])


def uploaded_tables(item, raw: dict, how: str) -> list[dict]:
    """The request tables a client sends for the item's workbook (--upload), each read as engine/server.py reads an
    uploaded sheet (sheet_table: its CSV under its canonical name, with the import record the importer made for it,
    whose title lines stand over the header of the grid). ``how``: "file", the
    workbook file through the browser's importer, one table a worksheet (named for the file when it holds one sheet,
    as web/public/index.html names it), or a CSV file as its text; "grids", the loader's tabs through the importer as
    a live host's cells; "sidebar", the workbook file's tabs as the Sheets add-on reads and sends them;
    "csv", each tab rendered to CSV text."""
    tabs = [tab for tab in raw.get("tabs") or () if (tab.get("sheetType") or "grid") == "grid"]
    path = eval_sets.fresh_file(item) if how in ("file", "sidebar") and not item.tab else None     # the tabs set's workbooks are no files
    if path is not None and path.suffix.lower() == ".csv":
        sheets = ((path.stem, path.read_bytes().decode("utf-8-sig", errors="replace"), None),)
    elif how == "file":
        held = _imported("file", str(path))
        sheets = held if len(held) > 1 else tuple((path.stem, text, record) for _name, text, record in held)
    elif how in ("grids", "sidebar"):
        # the sidebar's: every tab and the one in view, for the add-on's own plan and read (regress/upload_sheets.js)
        body = json.dumps({"tabs": tabs, "inView": eval_sets.open_tab(item)} if how == "sidebar" else tabs, ensure_ascii=False, sort_keys=True)
        source = Path(tempfile.gettempdir()) / f"upload-{how}-{hashlib.sha256(body.encode('utf-8')).hexdigest()[:20]}.json"
        if not source.exists():
            source.write_text(body, encoding="utf-8")
        sheets = _imported(how, str(source))
    else:
        sheets = tuple((tab["name"], csv_text([list(row) for row in tab.get("rows") or ()]), None) for tab in tabs if tab.get("rows"))
    return sent_tables(sheets)


def sent_tables(sheets) -> list[dict]:
    """The request tables engine/server.py makes of the sheets a client sends ((name, CSV text, import record) each),
    through its own checks: validate_tables (the request's characters) and _sheet_readings (its columns, the
    workbook's cells, counted on each CSV before a row is built), then each read (sheet_table). A client sends a CSV file as its text, checked by no
    importer, so these are the limits a person meets with it: the dev replay sent such text to the served entry
    unchecked, and fresh dev's Seattle bicycle counter (122,675 rows) was answered where the engine refused it
    (2026-12-10; the cell limit governs a tab's rows since 2026-12-16). Raises UploadRefused with what the engine
    says, the table's name quoted."""
    from engine.request_validation import RequestValidationError, validate_tables
    from engine.server import _sheet_readings, sheet_table
    try:
        sent = validate_tables([{"name": name, "data": text, "import": record} for name, text, record in sheets])
    except RequestValidationError as error:
        raise UploadRefused(str(error)) from None
    try:
        _sheet_readings(sent)
    except RequestValidationError as error:
        refused = str(error)
        name = next((sheet["name"] for sheet in sent if refused.startswith(f"{sheet['name']} ")), None)
        raise UploadRefused(f"“{name}”{refused[len(name):]}" if name else refused) from None
    return [sheet_table(sheet) for sheet in sent]


def upload_of(name: str, args) -> str | None:
    """The way set ``name``'s workbooks are uploaded under the run's --upload: UPLOADS, a workbook file under --upload
    sidebar as the sidebar reads it; ALWAYS_SENT's sets as their client sends them, in a plain run too."""
    if not args.upload and name not in ALWAYS_SENT:
        return None
    return "sidebar" if args.upload == "sidebar" and UPLOADS[name] == "file" else UPLOADS[name]


def tables_of(item, upload: str | None = None, unstyled: bool = False):
    """The request tables of the item's workbook: one per tab its loader built, each carrying that tab as its grid. With
    ``upload`` (a way of UPLOADS), the tables a client sends for it instead (uploaded_tables). ``unstyled``: each tab
    without its row styles (bold, fill, underline), said to be unread (engine/sheet/payload.py styleRead): the sheet as
    a client that parses the file can send it today, since the browser's reader reads values, formats, merges and
    formulas and no style."""
    try:
        with capturing():
            item.load()
    except _Payload as held:
        if upload is not None:
            return normalize_tables(uploaded_tables(item, held.raw, upload))
        tables = []
        for tab in held.raw.get("tabs") or ():
            rows = [list(row) for row in tab.get("rows") or ()]
            if unstyled:
                tab = {**{key: value for key, value in tab.items() if key != "rowStyles"}, "styleRead": False}
            tables.append({"name": tab["name"], "columns": [str(cell) for cell in rows[0]] if rows else [], "rows": rows[1:], "grid": tab})
        return normalize_tables(tables)
    raise RuntimeError(f"{item.id}: the loader read no workbook")


def kind_of(selection) -> str:
    return ERRED if selection.selected is None else WARNED if selection.warned else ANSWERED


def decisions_hash(rows: list[dict]) -> str:
    """What the mark formula is fitted on of a set's records, as one hash: each question's decisions (decided_rows) by
    their list, their pick's grade, how the pick stands beside the other lists' and the facts the mark read (to nine
    decimals: a platform's last digit is none of it). None of it depends on the formula that marked the records, so a
    formula fitted on a replay's records names, by this hash, the references that replay keeps
    (training/marks/fit.py's ``fitted_on``; ``added_unfitted``)."""
    held = sorted((row["id"], [[decision["list"], decision["right"], decision["alike"], decision["differs"], decision["unstated"], decision["over"],
                                None if decision["facts"] is None else {name: round(value, 9) for name, value in sorted(decision["facts"].items())}]
                               for decision in row.get("decided") or ()])
                  for row in rows if row and not unmeasured(row))
    return hashlib.sha256(json.dumps(held, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def selection_row(item, selection) -> dict:
    """A plain replay's record of the selection the engine made for ``item``: its kind, mark and label, every listed
    answer and its grade, the choice's own probabilities, and ``pick``, the listed candidate the selection served (the
    answered or warned one, or an erred answer's first answer: shown at once, before its retry), saved from the
    selection itself and graded by pick_right; None when nothing is listed."""
    shown = selection.selected if selection.selected is not None else selection.erred
    rows, stands = served_answer(selection, shown) if shown is not None else ((), None)
    kind = kind_of(selection)
    program = selection.programs[shown] if shown is not None else None
    row = dict(kind=kind, level=level_of(selection), label=label_of(kind, graded(item, rows)), mark=selection.confidence,
               listed=len(selection.rows), listed_answer=[answer_key(listed) for listed in selection.rows],
               listed_right=[graded(item, selection.answer(at)) for at in range(len(selection.rows))],
               choose_p=selection.probabilities, pick=shown, read_as=selection.pool[shown].evidence[0] if shown is not None else "",
               list=selection.listing, form=form_of(program) if program is not None else None,
               shape=list(shape_of(program)) if program is not None else None, decided=decided_rows(item, selection), stood=stood_row(selection),
               as_served=stands)
    if stands == DIFFERS:     # what the person gets is graded, not what the choice read
        row["served_right"] = graded(item, rows)
    return row


DIFFERS = "differs"


def _digits_apart(a, b) -> bool:
    """Two answers' rows the same but for a float's last digits (a candidate's sum on SQLite's floats beside the served
    program's exact decimal: 99753.95969969996 and 99753.9596997)."""
    if len(a) != len(b) or any(len(row) != len(other) for row, other in zip(a, b)):
        return False
    for row, other in zip(a, b):
        for x, y in zip(row, other):
            if str(x) == str(y):
                continue
            try:
                if not math.isclose(float(x), float(y), rel_tol=1e-9, abs_tol=1e-9):
                    return False
            except (TypeError, ValueError):
                return False
    return True


def served_answer(selection, at: int) -> tuple[tuple, str]:
    """(the rows to grade, how the served rows stand beside the rows the choice read) for listed candidate ``at``. A
    served request runs the chosen program through the deterministic emitters in exact decimals (engine/tables.py
    _run_member, engine/program/execute.py run_dual); the candidates, which the choice, the mark and the listed grades
    read, run on SQLite's floats. The two differ where a computed figure is compared, tied or rounded (4.35 + 4.35 +
    4.35 against 13.05: the review of 2026-12-25, class 1a), so the pick is run here as serving runs it, in the mode
    serving is set to: "same"; "close", a float's last digits apart (the answer the choice read); or DIFFERS, another
    answer than the choice read, which is graded as the person gets it and reported as a mismatch (compare): on dev's
    1,342 questions none differs (2026-12-25). A run that fails is named ("error: ...") and is a mismatch too."""
    from engine import config
    from engine.deterministic import ExecutionMode
    from engine.program.execute import answered, run_dual

    read = selection.answer(at)
    program = selection.programs[at]
    try:
        ran = run_dual(program, selection.tables, mode=ExecutionMode(config.deterministic_execution_mode()),
                       python_row_limit=config.deterministic_python_row_limit())
    except Exception as error:     # the served request would return this error in its envelope
        return read, f"error: {type(error).__name__}: {str(error)[:120]}"
    served = answered(program, ran.rows, selection.catalog)
    if [list(map(str, row)) for row in served] == [list(map(str, row)) for row in read]:
        return read, "same"
    return (read, "close") if _digits_apart(served, read) else (served, DIFFERS)


def decided_rows(item, selection) -> list[dict]:
    """Each list the choice was asked on (engine/program/answer.py Decided), the stock list first, as a record keeps
    it: the list's name, its decision's kind, mark and mass, its pick's grade (None where it picked nothing), that
    program's form and structure (engine/program/language.py form_of, shape_of), how the pick stands beside the other
    lists' (differs, unstated, over: answer.Decided), whether another answer reads word for word like
    it (alike), and the facts the mark read of it, each by its name. ``list`` on the record names the one of them that
    served. The mark is fitted on these rows (training/marks/fit.py): what serving read, rebuilt nowhere."""
    out = []
    for at, held in enumerate(selection.decided):
        choice = held.choice
        program = held.programs[choice.pick] if choice.pick is not None else None
        out.append({"list": held.listing, "kind": choice.kind, "mark": choice.mark, "mass": choice.mass,
                    "right": graded(item, selection.decided_answer(at)) if program is not None else None,
                    "form": form_of(program) if program is not None else None,
                    "shape": list(shape_of(program)) if program is not None else None,
                    "differs": held.differs, "unstated": held.unstated, "over": list(held.over), "alike": choice.alike is not None,
                    "facts": dict(choice.facts) if choice.facts is not None else None})
    return out


def stood_row(selection) -> dict | None:
    """How the answer stood once its lists had decided (engine/program/answer.py Stood), as a record keeps it: its mark
    alone, the marks of the answers the sheet's other layouts give (against) and of those its own lists chose (instead),
    what the holding call said the sheet does not hold, each with its probability, the way the tables were laid out for
    it where it is not the sheet's own layout's answer, and whether another reading reads word for word like it (alike:
    it is warned of at any mark). None for a question that listed nothing. The mark's fit reads the answer's level from
    these beside the lists' decisions (training/marks/fit.py served): what serving read, rebuilt nowhere."""
    stood = selection.stood
    if stood is None:
        return None
    return {"alone": stood.alone, "against": [one.mark for one in stood.against], "instead": [one.mark for one in stood.instead],
            "missing": dict(stood.missing), "laid": stood.laid, "alike": selection.alike}


def items_of(name, limit):
    """A dev set's questions (regress/eval_sets.py), the reference's order."""
    with capturing():
        source = (eval_sets.messy() if name == "messy" else eval_sets.wtq_dev_sample() if name == "wtq"
                  else eval_sets.fresh_dev() if name == "freshdev" else eval_sets.tabs() if name == "tabs"
                  else eval_sets.dated() if name == "dated" else eval_sets.fresh_mark() if name == "freshmark"
                  else eval_sets.databench("dev", max_rows=60000))
    return [item for item in source if item.label == "gold"][:limit]


def chosen(items, ids):
    """``items`` that --ids names (each by its id, 'fd/FD-0278', or its name in its set, 'FD-0278'); all without it."""
    return [item for item in items if not ids or item.id in ids or item.id.split("/", 1)[-1] in ids]


def graded(item, rows) -> bool:
    result = list(rows)
    return bool(result) and bool(item.grade(result) or (item.alternate is not None and item.alternate(result)))


def pick_right(row: dict) -> bool:
    """The engine's first answer right, whatever its mark: the listed candidate the selection itself served, saved by
    the replay as ``pick`` (the answered or warned one, or an erred answer's first answer, shown before its retry),
    graded; no pick (nothing listed, a miss, an error) is not right. Never rebuilt from the saved probabilities: the
    engine weighs each candidate by the reading it rests on (closed.choose_answer's rests_on), which they do not hold,
    so a rebuilt pick called right a pick production did not make (the twelfth outside review, 2026-12-17). A record
    that saves no pick has none to grade."""
    if "pick" not in row:
        raise KeyError(f"{row.get('id')}: the record saves no pick (written before 2026-12-17): replay it to grade it")
    pick = row["pick"]
    if row.get("as_served") == DIFFERS:     # the served rows are another answer than the choice read: theirs is the grade
        return bool(row.get("served_right"))
    return pick is not None and bool((row.get("listed_right") or [])[pick])


def gate(rows: list[dict], held: dict) -> dict:
    """A run against its reference on the same questions: built (some listed answer right), the engine's first answer
    right (pick_right: its own pick, whatever its mark), its wins and losses, and the unwarned wrong answers, each
    before and after; and ``added``: the answers the run gives unmarked that the reference did not, and how many of
    them are wrong. Neither side gets a win when only one run measured the question."""
    counts = {"paired": 0, "built": 0, "reference_built": 0, "pick": 0, "reference_pick": 0,
              "wins": 0, "losses": 0, "unwarned_wrong": 0, "reference_unwarned_wrong": 0, "added": [0, 0]}
    for row in rows:
        theirs = held.get(row["id"])
        if theirs is None or unmeasured(row) or unmeasured(theirs):
            continue
        counts["paired"] += 1
        mine_pick, their_pick = pick_right(row), pick_right(theirs)
        counts["built"] += any(row.get("listed_right") or [])
        counts["reference_built"] += any(theirs.get("listed_right") or [])
        counts["pick"] += mine_pick
        counts["reference_pick"] += their_pick
        counts["wins"] += mine_pick and not their_pick
        counts["losses"] += their_pick and not mine_pick
        counts["unwarned_wrong"] += row.get("label") == "wrong"
        counts["reference_unwarned_wrong"] += theirs.get("label") == "wrong"
        if row.get("level") in UNMARKED and theirs.get("level") not in UNMARKED:     # given unmarked by this run alone
            counts["added"][0] += 1
            counts["added"][1] += not mine_pick
    return counts


def refit_owed(name: str, rows: list[dict], held: dict, fitted_on: dict) -> str | None:
    """Why a run's records of set ``name`` cannot become its reference yet, or None: the run gives answers unmarked
    that its reference (``held``) did not, and the mark formula in place was not fitted on this run's decisions
    (``fitted_on``: each set the formula is fitted on with the hash of its decisions, decisions_hash). A change that
    adds answers adds them to what the mark describes; its formula is fitted on them in the same change
    (training/marks/fit.py --reference on this run's records, promoted, the set replayed), not after it: of the 24 dev
    answers the engine came to give unmarked between 2026-12-20 and 2026-12-25 six were wrong, under a formula fitted
    before any of them. A set the formula is not fitted on owes none, no fit being able to pay it: the demo set,
    graded on rows, and the tabs set, read for what a client sends."""
    if name not in fitted_on:
        return None
    added = [row for row in rows if row.get("level") in UNMARKED and (held.get(row["id"]) or {}).get("level") not in UNMARKED]
    if not added or fitted_on[name] == decisions_hash(rows):
        return None
    wrong = sum(not pick_right(row) for row in added)
    return (f"it gives {len(added)} answers unmarked that the reference did not ({wrong} of them wrong), and the mark formula in place "
            f"was not fitted on this run's decisions: fit it on them (python -m training.marks.fit --reference <this run's "
            f"records>), promote it, and replay")


def label_of(kind: str, right: bool) -> str:
    """The per-answer label; an answer most likely wrong (closed.ERRED, retried in serving) is "asked", whether or not
    its first answer is right: the summary counts those right apart (asked_first_right, by pick_right)."""
    if kind == ERRED:
        return "asked"
    return ("flagged_" if kind == WARNED else "") + ("right" if right else "wrong")


# Stage attribution
# Each question at the first stage that loses it, in serving order (--stages). One map for every runner: run_public.py
# labels its engine runs and the wtq-train oracle with these names, and no other vocabulary is kept.
#   right             the first answer is right (on fresh dev, its program is the gold's on the edit pair, or untold)
#   ambiguous gold    the first answer is not the key's, and every frontier system measured on the question alone
#                     (DOUBT_RUN) computes the engine's answer, not the key's: the key is in doubt
#   reading           no candidate is right at depth DEEP, and the taught reading (a teacher shown the gold program
#                     answers the closed questions) builds one, or says the compiled sheet or the shortlist lacks it
#   language          ... the taught reading says the reading call offers no option for the operation
#   builder           ... the taught reading says its options hold it and no candidate built from them computes it
#   pruned            a right program decoded and never run: in the served 50 past the lines-read budget, or deeper
#   executed wrong    the first answer's own program, recalculated as its emitted formula by LibreOffice, is right
#   listed not picked a listed answer is right (on fresh dev, a program the edit pair does not tell from the gold's)
#   wrong program     the first answer's number is right and its program is not the gold's (fresh dev's edit pair)
#   retry lost        the first answer is right and the owed retry served a wrong one (the default stage only)
#   not built         no candidate is right at depth DEEP and nothing recorded classes it
#   unmeasured        the replay missed or failed, or the evidence could not be read
STAGES = ("right", "ambiguous gold", "reading", "language", "builder", "pruned", "executed wrong", "listed not picked",
          "wrong program", "retry lost", "not built", "unmeasured")
DEEP = 500                         # the depth a reading is decoded to when no listed answer is right
DOUBT_RUN = "2026-11-29-alone"     # the frontier systems alone on the dev sets (regress/sets/public/records)
DOUBT_SETS = {"freshdev": "freshdev", "messy": "messy", "wtq": "wtq-dev", "databench": "databench-dev"}
DOUBT_SYSTEMS = ("neon", "opus")
TAUGHT_LACKING = {"sheet": ("reading", "sheet"), "offered": ("reading", "shortlist"), "operation": ("language", "operation"),
                  "nothing": ("builder", "nothing")}
SOFFICE = "PREREASONER_SOFFICE"    # the LibreOffice executable, where it is not on PATH as soffice
RECALC_TAB = "_recalc"
SAME, DIFFERS, UNMOVED = "same", "differs", "unmoved"


def first_stage(first_right: bool | None, listed_right, *, identity: dict | None = None, deep: dict | None = None,
                recalc: dict | None = None, doubt: bool = False, unbuilt: tuple[str, str] | None = None) -> tuple[str, str]:
    """(stage, detail) of one question's first answer, from what the run measured (STAGES, in serving order).
    first_right: the first answer graded by its key (None: unmeasured); listed_right: each listed answer's grade;
    identity: the edit pair's verdicts ({"pick": verdict, "listed": {rank: verdict}}, fresh dev); deep: deep_search's
    record; recalc: recalculated's record for the first answer; doubt: the frontier's evidence (frontier_doubt);
    unbuilt: the taught reading's class of an unbuilt question (taught_class)."""
    identity = identity or {}
    if first_right is None:
        return "unmeasured", "the replay missed or failed"
    if first_right:
        verdict = identity.get("pick")
        if verdict == DIFFERS:
            return "wrong program", "its answer and the gold program's part on the edit pair"
        return "right", verdict or ""
    if doubt:
        return "ambiguous gold", "every frontier system computes the engine's answer"
    if recalc and recalc.get("right"):
        return "executed wrong", "its formula recalculated is right"
    listed = identity.get("listed") or {}
    right_at = [at for at, flag in enumerate(listed_right or ()) if flag]
    kept = [at for at in right_at if listed.get(str(at)) != DIFFERS]
    if kept:
        return "listed not picked", f"rank {kept[0] + 1}"
    if deep and deep.get("found"):
        return "pruned", f"{deep['found']} rank {deep['rank']}"
    if deep is None or not deep.get("searched"):
        return "unmeasured", "no deep decode" + (" (listed answers right by number only)" if right_at else "")
    if unbuilt is not None:
        return unbuilt
    return "not built", f"absent at {deep.get('depth')}" + (", listed answers right by number only" if right_at else "")


def default_stage(first: tuple[str, str], first_right: bool | None, final_right: bool | None) -> tuple[str, str]:
    """The stage of what the person holds by default: the first answer's, or, where the mark owed a retry
    (final_right: the served answer after it), the retry's: right where it answered right, retry lost where it
    replaced a right first answer."""
    if final_right is None or first_right is None:
        return first
    if first_right and not final_right:
        return "retry lost", ""
    if final_right and not first_right:
        return "right", "the retry's answer"
    return first


def transitions(pairs) -> dict:
    """A retry's transitions over (first answer right, answer held after it right) pairs: won, lost, right kept, wrong
    kept. Owed retries (the mark very likely wrong) and offered ones (a click on a likely-wrong answer) are counted
    apart by their callers, never summed."""
    counts = {"won": 0, "lost": 0, "right kept": 0, "wrong kept": 0}
    for first, final in pairs:
        counts["won" if final and not first else "lost" if first and not final else "right kept" if first else "wrong kept"] += 1
    return counts


def retried_right(first_right: bool, outcome: str) -> bool:
    """What the person holds after a retry (retry_outcome): its answer where that took the first one's place, the first
    answer where it stays; the sheet said not to answer it is not right."""
    return outcome == "right" or (outcome == "failed" and first_right)


def stage_matrix(rows: list[dict], theirs: dict, field: str = "stage") -> dict:
    """Paired: each question both runs staged, as "their stage -> this run's" with its count, and the paired wins and
    losses of the first answer (gate)."""
    matrix = collections.Counter()
    for row in rows:
        other = theirs.get(row["id"])
        if other is not None and row.get(field) and other.get(field):
            matrix[f"{other[field]} -> {row[field]}"] += 1
    counts = gate(rows, theirs)
    return {"transitions": dict(sorted(matrix.items())), "wins": counts["wins"], "losses": counts["losses"]}


def stage_counts(rows: list[dict], items) -> dict:
    """A set's stages, first and default, with each stage's counts by the question's form."""
    form = {item.id: item.form for item in items}
    out = {}
    for field in ("stage", "default_stage"):
        by = collections.Counter(row[field] for row in rows if row.get(field))
        forms = collections.defaultdict(collections.Counter)
        for row in rows:
            if row.get(field):
                forms[row[field]][form.get(row["id"], "")] += 1
        out[field] = {stage: {"n": by[stage], "forms": dict(forms[stage].most_common())} for stage in STAGES if by[stage]}
    return out


class Observed:
    """The served path's own decode and run list for the question in hand, seen from the evaluator. While it holds,
    Decoder.decode and engine.program.answer's verify pass every result through unchanged; it keeps the answer's decode
    (the last decode at answer.DECODE_K before the run list: the reading, its weights and the 50 programs) and the run
    list with the tables it ran on. No served module holds a hook for it."""

    def __init__(self):
        self.clear()

    def clear(self) -> None:
        self.last = self.answer = None
        self.verified, self.tables, self.expected = (), None, None

    def __enter__(self):
        from engine.program import answer as answer_module
        from engine.program.decoder import Decoder
        self._decoder, self._module = Decoder, answer_module
        real_decode, real_verify = Decoder.decode, answer_module.verify
        self._real = (real_decode, real_verify)
        held = self

        def decode(decoder, reading, **options):
            decoded = real_decode(decoder, reading, **options)
            if options.get("k", answer_module.DECODE_K) == answer_module.DECODE_K:
                held.last = (decoder, reading, options, decoded.programs)
            return decoded

        def verify(programs, tables, expected=None, **options):
            verified = real_verify(programs, tables, expected, **options)
            held.answer, held.verified, held.tables, held.expected = held.last, verified, tables, expected
            return verified

        Decoder.decode, answer_module.verify = decode, verify
        return self

    def __exit__(self, *exc) -> None:
        self._decoder.decode, self._module.verify = self._real


def presented(verified, catalog) -> tuple:
    """A run candidate's answer as the person is shown it (engine/program/execute.py answered)."""
    from engine.program.execute import answered
    if verified.result is None or not verified.result.rows:
        return ()
    return answered(verified.scored.program, verified.result.rows, catalog)


def deep_search(observed: Observed, right) -> dict:
    """Where a right program stands that the run list does not hold: one the served 50 decoded and the lines-read budget
    never ran ("budget"), else the first in the same reading decoded DEEP deep, in the decoder's own order, each program
    by identity and those of the 50 passed over ("deeper"). right(verified) judges a run candidate."""
    from engine.program.verifier import verify_one
    if observed.answer is None or observed.tables is None:
        return {"searched": False}
    decoder, reading, options, served = observed.answer
    began = time.perf_counter()
    for at in range(len(observed.verified), len(served)):
        if right(verify_one(served[at], observed.tables, observed.expected)):
            return {"searched": True, "found": "budget", "rank": at + 1, "depth": len(served), "seconds": round(time.perf_counter() - began, 1)}
    deeper = decoder.decode(reading, **{**options, "k": DEEP}).programs
    in_served = {scored.program for scored in served}
    for at, scored in enumerate(deeper):
        if scored.program not in in_served and right(verify_one(scored, observed.tables, observed.expected)):
            return {"searched": True, "found": "deeper", "rank": at + 1, "depth": len(deeper), "seconds": round(time.perf_counter() - began, 1)}
    return {"searched": True, "found": None, "depth": len(deeper), "seconds": round(time.perf_counter() - began, 1)}


@functools.lru_cache(maxsize=1)
def _fresh_keys() -> dict:
    """{fd/<id>: (answer type, key)} of fresh dev's questions."""
    out = {}
    with open(eval_sets.FRESH_DEV / "questions.jsonl", encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)
            out[f"fd/{row['id']}"] = (row["answer_type"], row["gold"])
    return out


def fresh_file(item) -> Path:
    """A fresh dev question's workbook file."""
    return eval_sets.FRESH_DEV / "workbooks" / Path(item.book).name


@functools.lru_cache(maxsize=1)
def _gold_runner():
    """Fresh dev's sandboxed program runner (regress/sets/fresh_dev/scripts/common.py run_program): the gold's own."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("fresh_dev_common", eval_sets.FRESH_DEV / "scripts" / "common.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run_program


def _column_index(letters: str) -> int:
    index = 0
    for letter in letters:
        index = index * 26 + ord(letter) - 64
    return index - 1


_ADDRESS = re.compile(r"^([A-Z]+)(\d+)$")
_CELL = re.compile(r'<((?:\w+:)?c) r="([A-Z]+\d+)"([^>]*?)(?:/>|>(.*?)</\1>)', re.S)
_VALUE = re.compile(r"<((?:\w+:)?v)>([^<]*)</\1>")
_PLAIN = re.compile(r"-?\d+(?:\.\d+)?")


def moved_by(tab: str, column: str) -> float:
    """The relative amount an edit pair moves a column's figures by: one part in 100 to two in 100, from the tab and the
    column's letters. A column moves as one, its printed totals with their parts, so every sum the sheet prints still
    holds and the sheet reads as it did (moving each cell apart turned printed totals into data lines); two columns
    move apart, so a figure of another column, or a sum across columns, never moves as the asked one does."""
    digest = hashlib.sha256(f"{tab}!{column}".encode("utf-8")).digest()
    return 0.01 + int.from_bytes(digest[:4], "big") / 2 ** 32 / 100


def column_letters(address: str) -> str:
    return address.rstrip("0123456789")


def edited_figures(catalog) -> dict[tuple[str, str], float]:
    """{(tab, address): figure} of every figure the catalog reads on any line, printed totals with their parts, a
    column it reads as dates aside."""
    from engine.program.semantics import cell_number
    out = {}
    for table in catalog.tables:
        for line in table.lines:
            for position, cell in line.cells.items():
                if position < 0 or cell is None or not getattr(cell, "address", None) or table.is_date_column(position):
                    continue
                number = cell_number(cell)
                if isinstance(number, (int, float)) and not isinstance(number, bool) and math.isfinite(number) and number != 0:
                    out[(line.tab, cell.address)] = float(number)
    return out


def moved_apart(catalog) -> dict[tuple[str, str], float]:
    """The line edit of an edit pair: inside each column, each two data lines next to each other (no printed line, blank
    row or other tab between them) moved apart by one amount, the first up and the second down, so every sum the sheet
    prints over a run of its lines holds as before. The column edit (moved_by) moves a column as one, so two programs
    keeping different lines of one column that give the same number agreed there (the Accuracy review of K5,
    2026-12-20: North 20 and South 20, verdict same). The amount is one part in 100 to two in 100 of the smaller of the
    two figures, from the tab, the column's letters and the first line's row, so no figure changes its sign. A line
    with no figure in the column ends a run; a run's last line of an odd count stays. {(tab, address): figure}."""
    from engine.program.semantics import cell_number

    def figure(line, position):
        cell = line.cells.get(position)
        if cell is None or not getattr(cell, "address", None):
            return None
        number = cell_number(cell)
        return float(number) if isinstance(number, (int, float)) and not isinstance(number, bool) and math.isfinite(number) and number != 0 else None

    out = {}
    for table in catalog.tables:
        for position in range(len(table.table.columns)):
            if table.is_date_column(position):
                continue
            held = None     # (line, figure): the first line of a pair, waiting for the line under it
            for line, data in zip(table.lines, table.is_data):
                number = figure(line, position) if data else None
                if number is None:
                    held = None
                elif held is not None and held[0].tab == line.tab and held[0].row + 1 == line.row:
                    first, value = held
                    address = first.cells[position].address
                    digest = hashlib.sha256(f"{first.tab}!{column_letters(address)}!{first.row}".encode("utf-8")).digest()
                    amount = (0.01 + int.from_bytes(digest[:4], "big") / 2 ** 32 / 100) * min(abs(value), abs(number))
                    out[(first.tab, address)] = value + amount
                    out[(line.tab, line.cells[position].address)] = number - amount
                    held = None
                else:
                    held = (line, number)
    return out


def edit_xlsx(source: Path, target: Path, edits: dict[tuple[str, str], float]) -> int:
    """A copy of an .xlsx with each (tab, address) cell that holds a number set to its edit: a plain number, or a
    formula's cached value (its formula kept; a sum of its own column's cells moves with them); a text, a formula
    giving a text and an empty cell are their own, as is every other byte of the file. Returns the cells changed."""
    import zipfile
    from xml.etree import ElementTree
    with zipfile.ZipFile(source) as book:
        names = book.namelist()
        workbook = ElementTree.fromstring(book.read("xl/workbook.xml"))
        relations = ElementTree.fromstring(book.read("xl/_rels/workbook.xml.rels"))
        targets = {rel.get("Id"): rel.get("Target") for rel in relations}
        sheets = {}
        for sheet in workbook.iter():
            if sheet.tag.endswith("}sheet"):
                rid = next(value for key, value in sheet.attrib.items() if key.endswith("}id"))
                path = targets[rid].lstrip("/")
                sheets[path if path.startswith("xl/") else "xl/" + path] = sheet.get("name")
        changed = 0
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
            for name in names:
                data = book.read(name)
                tab = sheets.get(name)
                wanted = {address: value for (where, address), value in edits.items() if where == tab} if tab is not None else {}
                if wanted:
                    def put(match, wanted=wanted):
                        nonlocal changed
                        tag, address, attributes, inner = match.groups()
                        if address not in wanted or inner is None:
                            return match.group(0)
                        kind = re.search(r'\st="([^"]*)"', attributes)
                        if kind is not None and kind.group(1) != "n":
                            return match.group(0)
                        value = _VALUE.search(inner)
                        if value is None:
                            return match.group(0)
                        changed += 1
                        written = repr(float(wanted[address]))
                        return match.group(0).replace(value.group(0), f"<{value.group(1)}>{written}</{value.group(1)}>", 1)
                    data = _CELL.sub(put, data.decode("utf-8")).encode("utf-8")
                out.writestr(book.getinfo(name), data)
    return changed


def edit_csv(source: Path, target: Path, edits: dict[tuple[str, str], float]) -> int:
    """A copy of a .csv with each addressed cell written as a plain number (digits, a sign, one point) set to its edit
    (the tab is the file's one); every other cell's text is its own. Returns the cells changed."""
    where = {}
    for (_tab, address), value in edits.items():
        found = _ADDRESS.match(address)
        if found:
            where[(int(found.group(2)) - 1, _column_index(found.group(1)))] = value
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            with open(source, encoding=encoding, newline="") as held:
                rows = [list(row) for row in csv.reader(held)]
            break
        except UnicodeDecodeError:
            continue
    changed = 0
    for (r, c), value in where.items():
        if r < len(rows) and c < len(rows[r]) and _PLAIN.fullmatch(rows[r][c].strip()):
            rows[r][c] = repr(float(value))
            changed += 1
    with open(target, "w", encoding="utf-8", newline="") as out:
        csv.writer(out).writerows(rows)
    return changed


def _shape(catalog) -> tuple:
    return tuple((table.id, table.tab, len(table.lines), tuple(table.is_data), tuple((column.name, column.kind) for column in table.columns))
                 for table in catalog.tables)


EDITS = ("columns", "lines")     # the edit pair's two edited files, in order


class EditPair:
    """Program identity on fresh dev: the question's workbook edited twice, the gold program (the set's
    pandas) run on each edited file and each checked program run on each as the engine compiles it. The column edit
    moves every figure its catalog reads by its column's own amount (moved_by): a figure of another column, or a sum
    across columns, moves apart from the asked one. The line edit moves each two neighbouring data lines of a column
    apart, every printed sum holding (moved_apart): another line of the asked column moves apart from the asked one.
    A program is the gold's where both answers agree on every edited file the engine reads as it reads the workbook;
    they differ on one, it is not; neither moving on any tells nothing (unmoved). An edited file the engine compiles to
    other tables is no pair; where both are, the verdict says why."""

    def __init__(self, item, catalog):
        self.item, self.catalog = item, catalog
        self.answer_type, self.key = _fresh_keys()[item.id]
        self._built: dict | None = None

    def _edit(self, name: str) -> dict:
        from engine.program.store import RequestTables
        source = fresh_file(self.item)
        folder = Path(tempfile.mkdtemp(prefix="editpair-"))
        try:
            target = folder / "workbooks" / source.name
            target.parent.mkdir(parents=True)
            if name == "columns":
                edits = {(tab, address): value * (1 + moved_by(tab, column_letters(address))) for (tab, address), value in edited_figures(self.catalog).items()}
            else:
                edits = moved_apart(self.catalog)
            changed = (edit_xlsx if source.suffix.lower() == ".xlsx" else edit_csv)(source, target, edits) if edits else 0
            if not changed:
                return {"error": "no figure to edit"}
            edited = eval_sets._fresh_loader(self.item.book, folder)()
            if _shape(edited) != _shape(self.catalog):
                return {"error": "the edited file compiles to other tables"}
            ok, value, error = _gold_runner()(self.item.program, source.name, source=str(target))
            if not ok:
                return {"error": f"the gold program failed on the edit: {error}"}
            return {"changed": changed, "tables": RequestTables(edited), "gold": value,
                    "gold_moved": not eval_sets.fresh_agree(self.answer_type, value, self.key, self.item.question)}
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def _build(self) -> dict:
        if self._built is None:
            self._built = {name: self._edit(name) for name in EDITS}
        return self._built

    def edits(self) -> dict[str, str]:
        """Each edit's use: "read" where its file reads as the workbook does, else why it is no pair."""
        return {name: built.get("error", "read") for name, built in self._build().items()}

    def verdict(self, program, rows) -> str:
        """SAME, DIFFERS or UNMOVED for one program whose answer on the workbook is ``rows``; else what kept it from a pair."""
        from engine.program.execute import answered, run
        found = []
        for built in self._build().values():
            if "error" in built:
                continue
            try:
                result = run(program, built["tables"])
                after = answered(program, result.rows, built["tables"].catalog) if result.rows else ()
            except Exception as error:     # the program on the edited tables: recorded, never raised
                return f"the program failed on the edit: {type(error).__name__}"
            agrees = bool(after) and eval_sets.fresh_grade(after, self.answer_type, built["gold"], self.item.question)
            if not agrees:
                return DIFFERS
            found.append(answer_key(tuple(after)) != answer_key(tuple(rows)) or built["gold_moved"])
        if not found:
            return next(iter(self._build().values()))["error"]
        return SAME if any(found) else UNMOVED


def soffice() -> str | None:
    """The LibreOffice executable (PREREASONER_SOFFICE, else soffice on PATH), or None."""
    return os.environ.get(SOFFICE) or shutil.which("soffice") or shutil.which("soffice.com")


def recalculated(item, program, tables, rows, office=None) -> dict:
    """The emitted formula (engine/program/output.py formula) of a fresh dev answer, put on a new tab of its workbook
    and recalculated by LibreOffice: its value, whether it is the engine's answer (agrees) and the key's (right).
    status: recalculated, no formula (the answer has none to paste), not a figure (an answer of names or yes or no),
    absent (no LibreOffice on this machine) or failed. office: the command that converts (soffice() by default)."""
    import openpyxl
    from engine.program.output import formula
    answer_type, key = _fresh_keys()[item.id]
    text = formula(program, tables)
    if "NA()" in text:
        return {"status": "no formula"}
    if answer_type != "number":
        return {"status": "not a figure", "formula": text[:300]}
    office = office or soffice()
    if office is None:
        return {"status": "absent", "formula": text[:300]}
    source = fresh_file(item)
    with tempfile.TemporaryDirectory(prefix="recalc-") as folder:
        book_path, out = Path(folder) / "recalc.xlsx", Path(folder) / "out"
        if source.suffix.lower() == ".xlsx":
            book = openpyxl.load_workbook(source)
        else:     # a csv is the one tab the catalog names, its plain numbers as numbers (as eval_sets.fresh_workbook reads it)
            book = openpyxl.Workbook()
            sheet = book.active
            sheet.title = tables.catalog.tables[0].tab
            with open(source, encoding="utf-8-sig", errors="replace", newline="") as held:
                for row in csv.reader(held):
                    sheet.append([float(cell) if _PLAIN.fullmatch(cell.strip()) else cell for cell in row])
        book.create_sheet(RECALC_TAB)["A1"] = text
        book.save(book_path)
        try:
            command = [office] if isinstance(office, str) else list(office)
            subprocess.run([*command, "--headless", "--norestore", "--convert-to", "xlsx", "--outdir", str(out), str(book_path)],
                           check=True, capture_output=True, timeout=600)
            value = openpyxl.load_workbook(out / book_path.name, data_only=True)[RECALC_TAB]["A1"].value
        except Exception as error:     # a failed recalculation is recorded, never raised
            return {"status": "failed", "formula": text[:300], "error": f"{type(error).__name__}: {str(error)[:160]}"}
    found = eval_sets.fresh_answer([(value,)], answer_type) if value is not None else None
    return {"status": "recalculated", "formula": text[:300], "value": value,
            "agrees": found is not None and eval_sets.fresh_agree(answer_type, found, eval_sets.fresh_answer(list(rows), answer_type, key), item.question),
            "right": found is not None and eval_sets.fresh_agree(answer_type, found, key, item.question)}


def _first_cells(rows) -> list[str]:
    def norm(cell):
        try:
            return repr(round(float(str(cell).replace(",", "")), 6))
        except ValueError:
            return " ".join(str(cell).split()).lower()
    return sorted(norm(row[0]) for row in list(rows)[:3] if row)


@functools.lru_cache(maxsize=8)
def frontier_answers(name: str) -> dict[str, list]:
    """{question id: [(system, right, its first rows)]} of the frontier systems alone on dev set ``name`` (DOUBT_RUN)."""
    out = collections.defaultdict(list)
    folder = eval_sets.SETS / "public" / "records" / DOUBT_RUN / DOUBT_SETS.get(name, name)
    for system in DOUBT_SYSTEMS:
        path = folder / f"{system}.jsonl.gz"
        if path.exists():
            with gzip.open(path, "rt", encoding="utf-8") as held:
                for line in held:
                    row = json.loads(line)
                    if not row.get("error"):
                        out[row["id"]].append((system, bool(row.get("right")), row.get("answer") or []))
    return dict(out)


def frontier_doubt(name: str, question_id: str, rows) -> bool:
    """The key in doubt: every frontier system measured alone on the question (each of DOUBT_SYSTEMS that holds a
    record) is graded wrong and computes the engine's answer (the first cells of the first three rows)."""
    theirs = frontier_answers(name).get(question_id) or []
    ours = _first_cells(rows)
    return bool(theirs) and bool(ours) and all(not right and _first_cells(answer) == ours for _system, right, answer in theirs)


@functools.lru_cache(maxsize=8)
def taught_records(run: str, name: str) -> dict:
    path = eval_sets.SETS / "public" / "records" / run / name / "taught.jsonl.gz"
    if not path.exists():
        return {}
    with gzip.open(path, "rt", encoding="utf-8") as held:
        return {row["id"]: row for row in map(json.loads, held)}


def taught_class(run: str | None, name: str, question_id: str) -> tuple[str, str] | None:
    """An unbuilt question's stage from the taught run (run_public.py --system taught: the engine's closed questions
    answered by a teacher shown the gold program): reading where the taught reading builds a right answer, else what
    the teacher says the reading call's options lack (TAUGHT_LACKING); None without a taught record."""
    theirs = taught_records(run, name).get(question_id) if run else None
    if theirs is None or theirs.get("kind") == "error":
        return None
    if theirs.get("engine"):
        return "reading", "taught answer right"
    if any(theirs.get("listed_right") or []):
        return "reading", "taught reading lists a right answer"
    said = next((said for said in theirs.get("taught") or () if "form" in said["questions"]), None)
    return TAUGHT_LACKING[said["lacking"] if said else "nothing"]


def staged(item, name: str, selection, row: dict, observed: Observed, taught: str | None) -> None:
    """--stages: the evidence for one question's stage, measured beside its replay, and its stages (first and default),
    written into its row. Nothing here is a reference field: the replay's parity is untouched."""
    first_right = None if row.get("miss") is not None or row.get("error") is not None or selection is None else pick_right(row)
    evidence: dict = {}
    pair = EditPair(item, selection.catalog) if item.id.startswith("fd/") and item.program and selection is not None and selection.catalog is not None else None

    def right_program(program, rows) -> bool:
        if not graded(item, rows):
            return False
        return pair is None or pair.verdict(program, rows) != DIFFERS

    if first_right is not None and selection is not None:
        pick = row["pick"]
        if pair is not None:
            identity: dict = {}
            if first_right:
                identity["pick"] = pair.verdict(selection.programs[pick], selection.answer(pick))
            else:
                identity["listed"] = {str(at): pair.verdict(selection.programs[at], selection.answer(at))
                                      for at, flag in enumerate(row.get("listed_right") or ()) if flag}
            evidence["identity"] = identity
            evidence["edits"] = pair.edits()
        if not first_right:
            rows = selection.answer(pick) if pick is not None else ()
            evidence["doubt"] = frontier_doubt(name, item.id, rows) if rows else False
            if pair is not None and pick is not None and observed.tables is not None:
                evidence["recalc"] = recalculated(item, selection.programs[pick], observed.tables, rows)
            kept = [at for at, flag in enumerate(row.get("listed_right") or ()) if flag and (evidence.get("identity") or {}).get("listed", {}).get(str(at)) != DIFFERS]
            if not kept:
                catalog = observed.tables.catalog if observed.tables is not None else selection.catalog

                def right_run(one) -> bool:
                    shown = presented(one, catalog)
                    return bool(shown) and right_program(one.scored.program, shown)
                evidence["deep"] = deep_search(observed, right_run)
    stage = first_stage(first_right, row.get("listed_right"), identity=evidence.get("identity"), deep=evidence.get("deep"),
                        recalc=evidence.get("recalc"), doubt=bool(evidence.get("doubt")),
                        unbuilt=taught_class(taught, name, item.id) if (evidence.get("deep") or {}).get("searched") and not evidence["deep"].get("found") else None)
    final = retried_right(bool(first_right), row["retry"]["outcome"]) if row.get("retry") and first_right is not None else None
    row["stage"], row["stage_detail"] = stage
    row["default_stage"], row["default_detail"] = default_stage(stage, first_right, final)
    row["evidence"] = evidence


def reference(name: str, folder: Path = REFERENCE) -> dict:
    """Each question's reference: its record in the set's last kept measurement; none for a set never kept, whose every
    question then differs (compare)."""
    path = folder / f"{name}.jsonl.gz"
    if not path.exists():
        return {}
    with gzip.open(path, "rt", encoding="utf-8") as source:
        return {row["id"]: row for row in map(json.loads, source) if row}


KEPT_ON = "kept.json"     # beside a reference folder's sets: {set: what it was kept on, and the gate record that kept it}
STAMPED = ("engine_hash", "measure", "settings")     # what a reference is kept on (regress/run_public.py stamp_now)


def kept_on(name: str, folder: Path = REFERENCE) -> dict | None:
    """What set ``name``'s reference in ``folder`` was kept on (KEPT_ON): the engine's hash, with the measure and the
    settings where its keep recorded them (one kept before 2026-12-25 names the engine alone); None where no keep is
    recorded."""
    path = folder / KEPT_ON
    held = (json.loads(path.read_text(encoding="utf-8")).get(name) or {}) if path.exists() else {}
    return {key: held[key] for key in STAMPED if key in held} if held.get("engine_hash") else None


def keep_reference(name: str, rows: list[dict], folder: Path = REFERENCE, kept: tuple = KEPT, on: tuple = (None, None)) -> None:
    """A kept change's records as the set's reference: the fields KEPT, one line each, no timestamp in the archive; and
    in KEPT_ON, what it was kept on (the engine's hash, the measure and the settings: regress/run_public.py check_gate's
    return) and the gate record that kept it (``on``). A set of no question is no reference."""
    if not rows:
        raise SystemExit(f"{name}: a set of no question is no reference")
    folder.mkdir(parents=True, exist_ok=True)
    written = folder / f"{name}.jsonl.gz.writing"     # written whole beside, then put in place: never half a reference
    with open(written, "wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=9) as sink:
        for row in rows:
            sink.write((json.dumps({key: row.get(key) for key in kept if key in row}, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
    os.replace(written, folder / f"{name}.jsonl.gz")
    path = folder / KEPT_ON
    held = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    held[name] = {**{key: (on[0] or {}).get(key) for key in STAMPED}, "gate": None if on[1] is None else Path(on[1]).as_posix()}
    path.write_text(json.dumps(held, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def keep_generation(keeps: list[tuple], refused: list[str]) -> None:
    """A run's references as one generation: every set it measured is kept, or none is. ``keeps`` holds each keepable
    set's keep_reference arguments, ``refused`` each set that cannot be kept. A run that kept messy and not freshdev
    left references of two engines side by side (the outside review's Y5, 2026-12-15)."""
    if refused:
        print(f"NOT kept any reference: a run's references are one generation, and {', '.join(refused)} cannot be kept "
              f"({len(keeps)} keepable set(s) left as they were)", flush=True)
        return
    for name, *rest in keeps:
        keep_reference(name, *rest)
        print(f"kept {name}'s reference ({len(rest[0])} questions)", flush=True)


class ServedEntry:
    """Each question as a served request: engine/knowledge.py KnowledgeReasoner.serve inside an analysis execution
    context on its own request database (regress/live_schema.py served, which the live suites use), then the retry its
    mark owes (KnowledgeReasoner.settled), as a chat client asks it after it has shown the answer. ``ask`` returns the
    engine's own answer and the settled one (the same response when no retry was owed or the retry did not answer)."""

    def __init__(self):
        from engine.kb_columns import kb_columns
        from engine.knowledge import KnowledgeReasoner
        from engine.prepared import knowledge
        from engine.program.stock import stock_reader
        from regress.live_schema import live_schema
        self.reasoner = KnowledgeReasoner()
        # Warmed as engine/server.py warms an instance before it takes questions, so a workbook's first question is
        # measured without the models' loads.
        stock_reader().warm()
        knowledge().base()
        kb_columns().warm()
        self.schema = live_schema().name
        self.first = None
        self.timing = {}

    def serve(self, tables, question, schema, active_sheet=None):
        """The engine's answer, timed as engine/server.py times a request: its one [timing] line printed, its phases
        kept (``timing``). ``active_sheet``: the tab the client names as in view (in_view)."""
        from engine import request_timing
        token = request_timing.begin("served")
        try:
            self.first = self.reasoner.serve(tables, question, schema, active_sheet=active_sheet)
            return self.first
        finally:
            self.timing = request_timing.snapshot()
            request_timing.emit("served")
            request_timing.end(token)

    def settled(self, response, tables, question, active_sheet=None):
        return self.reasoner.settled(response, tables, question, active_sheet=active_sheet)

    def ask(self, tables, question, active_sheet=None) -> tuple[dict, dict]:
        from regress.live_schema import served
        self.first = None
        final = served(self.schema, self.serve, tables, question, self.schema, active_sheet=active_sheet)
        return self.first, final

    def click(self, tables, question, held: dict, active_sheet=None) -> dict:
        """The Retry a likely-wrong answer offers, clicked: the request a client sends for it, served on its own request
        database as the answer was (KnowledgeReasoner.retry). The answer the person held stays where the retry neither
        answers nor asks, as for the retry a very-likely-wrong answer is owed (KnowledgeReasoner.settled)."""
        from regress.live_schema import served

        def retry(tables, question, active_sheet=None):
            return self.reasoner.retry(tables, question, active_sheet=active_sheet)

        again = served(self.schema, retry, tables, question, active_sheet=active_sheet)
        return again if isinstance(again, dict) and (again.get("result") is not None or again.get("clarify") is True) else held


def served_rows(response) -> list:
    """A served answer's rows, or none: a question back and an error hold none."""
    if not isinstance(response, dict) or response.get("clarify"):
        return []
    result = response.get("result")
    return list(result.get("rows") or []) if isinstance(result, dict) else []


def served_outcome(item, response) -> tuple[str, bool, bool]:
    """What a served response is to the person, whether it is right (by the set's key or an answer a review accepts
    beside it), and whether it is right by the key alone: an answer (graded on its rows), a question back ("asked";
    "parts" when the engine asks the chat for the question's parts), or an error."""
    if not isinstance(response, dict):
        return "error", False, False
    if response.get("clarify"):
        return ("parts" if response.get("decomposition_required") else "asked"), False, False
    rows = served_rows(response)
    if rows:
        return "answer", graded(item, rows), bool(item.grade(list(rows)))
    return "error", False, False


def kept_rows(rows: list) -> list:
    """The first rows of an answer as a served record keeps them (SERVED_ROWS of SERVED_CELLS cells, text clipped)."""
    return [[cell if isinstance(cell, (int, float, bool)) or cell is None else str(cell)[:SERVED_CHARS] for cell in list(row)[:SERVED_CELLS]] for row in rows[:SERVED_ROWS]]


def says_yes_or_no(rows: list) -> bool:
    """The answer is a verdict: one cell saying Yes or No, as the engine answers a yes or no (engine/program/execute.py)."""
    return len(rows) == 1 and len(rows[0]) == 1 and str(rows[0][0]) in ("Yes", "No")


def served_row(item, name: str, first: dict, final: dict) -> dict:
    check = first.get("check") if isinstance(first.get("check"), dict) else {}
    first_outcome, first_right, first_by_key = served_outcome(item, first)
    final_outcome, final_right, final_by_key = served_outcome(item, final)
    why = final.get("reason") if final.get("clarify") else final.get("error")
    first_rows, final_rows = served_rows(first), served_rows(final)
    return {"id": item.id, "set": name, "route": first.get("model"), "level": check.get("level"), "confidence": check.get("confidence"),
            "first": first_outcome, "first_right": first_right, "first_by_key": first_by_key, "final": final_outcome, "final_right": final_right,
            "final_by_key": final_by_key, "final_route": final.get("model"), "retried": final is not first and (final.get("check") or {}).get("state") == "retried",
            "yes_no": says_yes_or_no(final_rows or first_rows), "first_rows": kept_rows(first_rows), "final_rows": kept_rows(final_rows) if final is not first else None,
            "read_as": str(first.get("read_as") or "")[:300], "why": str(why)[:300] if why else None}


def served_summary(rows: list[dict], held: dict) -> dict:
    """A served run's counts: what the person gets and how many are right, before the retry (the engine's own answer)
    and after it, the retry's transitions owed and offered apart (transitions), and with the Retry of every likely-wrong answer clicked too (clicked_right: the click's answer where
    one was made, the served one elsewhere); by route and by mark; by the key alone, without the answers a review accepts beside it; the answers
    that say yes or no apart from the rest (the word alone does not show the reading was the question's: seven of
    fourteen right ones were not, reviewed 2026-11-28); and, against the reference's always-answering pick on the same
    questions (pick_right: the selection alone, below the served entry), the questions the served entry loses and gains."""
    def tally(key: str, right: str) -> dict:
        groups: dict = {}
        for row in rows:
            of = groups.setdefault(str(row.get(key)), {"n": 0, "right": 0})
            of["n"] += 1
            of["right"] += bool(row[right])
        return dict(sorted(groups.items()))

    counts = {"n": len(rows), "first_right": sum(row["first_right"] for row in rows), "final_right": sum(row["final_right"] for row in rows),
              "clicked_right": sum(bool(row.get("clicked_right", row["final_right"])) for row in rows),
              "first": tally("first", "first_right"), "final": tally("final", "final_right"), "route": tally("route", "first_right"),
              "level": tally("level", "first_right"), "retried": tally("retried", "final_right"),
              "by_key_alone": {"first_right": sum(bool(row.get("first_by_key", row["first_right"])) for row in rows), "final_right": sum(bool(row.get("final_by_key", row["final_right"])) for row in rows)},
              "yes_no": tally("yes_no", "final_right"),
              # the retry's transitions, owed (the mark very likely wrong) and offered (a likely-wrong answer's Retry, clicked) apart
              "retry_owed": transitions((row["first_right"], row["final_right"]) for row in rows if row.get("retried")),
              "retry_offered": transitions((row["first_right"], bool(row["clicked_right"])) for row in rows if row.get("clicked") is not None),
              "reference_pick": 0, "lost": {}, "gained": 0, "lost_ids": [], "gained_ids": []}
    for row in rows:
        theirs = held.get(row["id"])
        if theirs is None:
            continue
        picked = pick_right(theirs)
        counts["reference_pick"] += picked
        if picked and not row["first_right"]:
            where = f"{row['first']} / {row['route']}"
            counts["lost"][where] = counts["lost"].get(where, 0) + 1
            counts["lost_ids"].append(row["id"])
        elif row["first_right"] and not picked:
            counts["gained"] += 1
            counts["gained_ids"].append(row["id"])
    return counts


ERROR, REFUSED = "error", "refused"
# The database refused a connection: its slots (50, three of them reserved) are shared with production and with every
# served read and Chrome gate on this machine (fresh dev's E3, 2026-12-15: 12 questions lost so, then counted wrong).
SLOTS_REFUSED = "remaining connection slots are reserved"


def failure(error: Exception) -> str:
    """What a request that raised is in a record: an upload the client's limits refuse is the product's answer to that
    workbook (REFUSED: measured, kept, never asked again); anything else failed to measure the question (ERROR)."""
    return REFUSED if isinstance(error, UploadRefused) else ERROR


def unmeasured(row: dict) -> bool:
    """A record that measured nothing. Served: the engine gave no answer, its request raised or was served an error
    with no mark (a refused database connection is one; engine/tables.py answer_check marks every answer the engine
    gives); an answer with no rows carries its mark and is the engine's; the retry's failure after an answer is what
    the person was served, and the retry is not repeatable: both are measured. A plain replay's record: a body the
    recorded answers lack (a miss) or a request that raised (an error)."""
    if "first" not in row:
        return row.get("miss") is not None or row.get("error") is not None
    return row.get("first") == ERROR and row.get("level") is None


def compare(row: dict, held: dict, name: str) -> None:
    """A plain replay's record against this run's reference (``held``): its reference label and what differs from it
    (``differs``), the same for a question asked now and for one a resumed read keeps. A resumed row was compared with
    the reference of the run that wrote it: compared with nothing, an empty reference read as parity (the outside
    review's Y5, 2026-12-15)."""
    theirs = held.get(row["id"])
    differs = []
    row.pop("reference_label", None)
    if unmeasured(row) or name in WALLED:     # a walled set is held to no reference: nothing of it differs
        row["differs"] = []
        return
    if theirs is None or unmeasured(theirs):
        differs.append("no reference outcome")
    else:
        reference_label = theirs["label"]
        row["reference_label"] = reference_label
        mine, recorded = row.get("listed_answer") or [], theirs.get("listed_answer") or []
        if mine != recorded:
            first = next((i for i, (a, b) in enumerate(zip(mine, recorded)) if a != b), min(len(mine), len(recorded)))
            differs.append(f"listed answers ({len(mine)} vs {len(recorded)}, first differs at {first})")
        if row.get("choose_p") != theirs.get("choose_p"):
            differs.append("choice probabilities")
        if row.get("pick") != theirs.get("pick"):
            differs.append(f"pick {row.get('pick')} vs {theirs.get('pick')}")
        if row.get("mark") != theirs.get("mark"):     # the answer's mark moves where its label does not (2026-12-17)
            differs.append(f"mark {row.get('mark')} vs {theirs.get('mark')}")
        if (row.get("listed_right") or []) != (theirs.get("listed_right") or []):
            differs.append("listed grades")
        if row["label"] != reference_label:
            differs.append(f"label {row['label']} vs {reference_label}")
        if "list" in theirs and row.get("list") != theirs["list"]:     # a reference kept before 2026-12-25 names no list
            differs.append(f"list {row.get('list')} vs {theirs['list']}")
        if row.get("as_served") not in (None, "same", "close"):     # the person gets another answer than the choice read and the mark marks
            differs.append(f"the served rows are not the rows the choice read ({row['as_served']})")
        if name == "demo" and row.get("convert_to") != theirs.get("convert_to"):
            differs.append(f"currency {row.get('convert_to')} vs {theirs.get('convert_to')}")
    row["differs"] = differs


# Every label a plain replay writes (label_of), and every outcome a served record holds (served_outcome, failure)
LABELS = ("right", "wrong", "flagged_right", "flagged_wrong", "asked")
OUTCOMES = ("answer", "asked", "parts", "error", "refused")


def known(rows: list[dict], target: Path) -> list[dict]:
    """A resumed read's records, each one this runner writes: an id, and a label (plain) or a first and final outcome
    (served) it knows. A file holding any other is no record of this runner, and nothing of it is kept: rows labelled
    "bogus" were totalled as parity (the outside review's Y5, 2026-12-15)."""
    for row in rows:
        served = "first" in row
        if not isinstance(row.get("id"), str) or (
                served and (row.get("first") not in OUTCOMES or row.get("final") not in OUTCOMES)) or (
                not served and row.get("label") not in LABELS
                and not (unmeasured(row) and row.get("label") is None)):
            what = (row.get("first"), row.get("final")) if served else row.get("label")
            raise SystemExit(f"{target}: {row.get('id')!r} holds {what!r}, which this runner never writes: no record of it is resumed")
    return rows


def tally(counts: dict, row: dict) -> None:
    """A plain replay's record added to its set's counts: questions, misses, errors, mismatches with the reference,
    labels on measured questions only (its own and the reference's), the asked answers whose first answer is right (asked_first_right: shown at
    once before the retry, right by the engine's own pick), each mark's answers and how many are right, the retry's
    outcomes."""
    counts["n"] += 1
    counts["misses"] += row.get("miss") is not None
    counts["errors"] += row.get("error") is not None
    if unmeasured(row):
        return
    counts["mismatches"] += bool(row.get("differs"))
    counts["labels"][row["label"]] = counts["labels"].get(row["label"], 0) + 1
    if row["label"] == "asked" and pick_right(row):
        counts["asked_first_right"] = counts.get("asked_first_right", 0) + 1
    if row.get("reference_label") is not None:
        counts["reference_labels"][row["reference_label"]] = counts["reference_labels"].get(row["reference_label"], 0) + 1
    if row.get("level"):     # each of the four marks: how many answers carry it, and how many of those are right
        of = counts["levels"].setdefault(row["level"], {"answers": 0, "right": 0})
        of["answers"] += 1
        of["right"] += pick_right(row)
        if row.get("list"):     # and the same for each list that served (engine/program/answer.py STOCK, LATE, KINDS)
            of = counts.setdefault("lists", {}).setdefault(row["list"], {}).setdefault(row["level"], {"answers": 0, "right": 0})
            of["answers"] += 1
            of["right"] += pick_right(row)
    if row.get("as_served"):     # the pick as a served request gives it, beside the rows the choice read (served_answer)
        stands = row["as_served"] if row["as_served"] in ("same", "close", DIFFERS) else "error"
        counts.setdefault("as_served", {})[stands] = counts.setdefault("as_served", {}).get(stands, 0) + 1
    if "retry" in row:
        retried = counts.setdefault("retry", {})
        retried[row["retry"]["outcome"]] = retried.get(row["retry"]["outcome"], 0) + 1


def asked_again(rows: list[dict]) -> list[dict]:
    """The rows a resumed read keeps: each question once (its last row), and none that measured nothing (unmeasured):
    a failed request is asked again. A refusal by the upload limits is an answer and is kept. The one rule for every
    resumed read (a plain replay and --served here, regress/run_frozen.py)."""
    last: dict = {}
    for row in rows:
        last[row["id"]] = row
    return [row for row in last.values() if not unmeasured(row)]


def whole(rows: list[dict], items) -> dict:
    """Whether a read measured every question of its set, each once: none unmeasured, none missing, none repeated and
    none outside the set. A read that is not whole prints "incomplete" and is never kept, nor measured against."""
    ids = {item.id for item in items}
    seen = collections.Counter(row["id"] for row in rows)
    errors = sorted(row["id"] for row in rows if unmeasured(row))
    repeated, outside = sum(n > 1 for n in seen.values()), len(set(seen) - ids)
    return {"whole": bool(ids) and not errors and ids <= set(seen) and not repeated and not outside, "errors": len(errors),
            "missing": len(ids - set(seen)), "repeated": repeated, "outside": outside, "error_ids": errors[:50]}


def served_run(names: list[str], args, out: Path, replay: Replay, query_replay: QueryReplay) -> dict:
    """--served: every question of ``names`` through ServedEntry, one record each."""
    entry = ServedEntry()
    totals, keeps, refused = {}, [], []
    for name in names:
        items = chosen(items_of(name, args.limit), args.ids)
        held = reference(name)
        target = out / f"{name}.served.jsonl"
        measured = []
        if args.resume and target.exists():
            raw = target.read_text(encoding="utf-8")
            recorded = known([json.loads(line) for line in raw.splitlines() if line.strip()], target)
            measured = asked_again(recorded)
            if len(measured) != len(recorded):     # the file as it was is kept beside, never overwritten
                prior = target.with_name(f"{target.stem}.{time.strftime('%Y%m%dT%H%M%S')}.prior.jsonl")
                prior.write_bytes(raw.encode("utf-8"))
                print(f"{name}: {len(recorded) - len(measured)} recorded rows are asked again (errors, repeats); the file as it was: {prior}", flush=True)
        done = {row["id"] for row in measured}
        started = time.time()
        book, tables = None, None
        with open(target, "w", encoding="utf-8", newline="\n") as sink:
            for row in measured:     # each question once: a resumed file holds what it keeps, then what it asks
                sink.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            sink.flush()
            for at, item in enumerate(items):
                if item.id in done:
                    continue
                replay.used = []
                clock = time.perf_counter()
                try:
                    if workbook_key(item, upload_of(name, args)) != book:
                        book, tables = workbook_key(item, upload_of(name, args)), tables_of(item, upload_of(name, args), args.unstyled)
                    first, final = entry.ask(tables, item.question, in_view(item, upload_of(name, args), tables))
                    row = served_row(item, name, first if isinstance(first, dict) else {}, final if isinstance(final, dict) else {})
                    row["timing"] = {span: round(ms) for span, ms in sorted(entry.timing.items())}
                    if row["level"] == LIKELY_WRONG and row["first"] == "answer":
                        # the owner's table (2026-11-29): the set as served, and with every likely-wrong answer's Retry clicked
                        clicked = entry.click(tables, item.question, final, in_view(item, upload_of(name, args), tables))
                        row["clicked"], row["clicked_right"], _ = served_outcome(item, clicked)
                        row["clicked_rows"] = kept_rows(served_rows(clicked))
                except Exception as error:     # a refused upload is the product's answer; anything else failed to measure
                    row = {"id": item.id, "set": name, "route": None, "level": None, "confidence": None, "first": failure(error), "first_right": False,
                           "final": failure(error), "final_right": False, "final_route": None, "retried": False, "read_as": "",
                           "why": f"{type(error).__name__}: {str(error)[:200]}"}
                if SLOTS_REFUSED in str(row.get("why")):
                    print(f"SLOTS {name} {item.id}: the database refused a connection (its slots are shared with production, "
                          "every served read and a Chrome gate): asked again on --resume", flush=True)
                row["calls"] = sorted(replay.used)
                row["seconds"] = round(time.perf_counter() - clock, 3)
                theirs = held.get(item.id)
                if theirs is not None:
                    row["reference_label"], row["reference_pick"] = theirs["label"], pick_right(theirs)
                sink.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                sink.flush()
                measured.append(row)
                if row.get("reference_pick") and not row["first_right"]:
                    print(f"LOST {name} {item.id}: {row['first']} / {row['route']}: {item.question[:90]} | {row['why'] or row['read_as'][:120]}", flush=True)
                if (at + 1) % 25 == 0:
                    print(f"{name} {at + 1}/{len(items)} {round(time.time() - started)}s first right {sum(r['first_right'] for r in measured)} "
                          f"final right {sum(r['final_right'] for r in measured)}", flush=True)
        counts = served_summary(measured, held)
        counts.update(whole(measured, items))
        counts["seconds"] = round(time.time() - started, 1)
        counts["retry_tokens_sent"] = list(query_replay.tokens)
        totals[name] = counts
        print(json.dumps({"set": name, **counts}), flush=True)
        if not counts["whole"]:
            print(f"{name} incomplete: {counts['errors']} unmeasured, {counts['missing']} missing, {counts['repeated']} repeated, "
                  f"{counts['outside']} outside the set; --resume asks them again", flush=True)
        if args.keep and not counts["whole"]:
            print(f"NOT kept {name}'s served records: a set with an error or a missing question is never kept", flush=True)
            refused.append(name)
        elif args.keep:
            keeps.append((name, measured, SERVED_UPLOAD[args.upload] if args.upload else SERVED, SERVED_KEPT, args.kept_on))
    if args.keep:
        keep_generation(keeps, refused)
    return totals


@dataclass(frozen=True)
class DemoItem:
    """One question of the demo gate (tests/test_datasets.py: each dataset's prompt and its standalone eval.txt
    follow-ups, chat lines left out), graded on rows as vtdemo was (run_connected.py grade)."""
    id: str
    question: str
    book: str
    expected: object
    fx: bool
    folder: Path
    alternate = None

    def grade(self, rows) -> bool:
        return demo_grade(self.expected, self.fx, rows)


def demo_items(limit=None) -> list[DemoItem]:
    import tests.test_datasets as gate
    items = []
    for name in sorted(folder.name for folder in gate.DATASET_DIR.iterdir() if folder.is_dir() and folder.name in gate.EXPECTED):
        folder = gate.DATASET_DIR / name
        kind, want = gate.EXPECTED[name]
        questions = [((folder / "prompt.txt").read_text(encoding="utf-8").strip(), want, kind == "world+fx")]
        questions += [(question, expected, fx) for question, expected, fx, chat_only in (gate._eval_cases(folder) or []) if not chat_only]
        items.extend(DemoItem(f"{name}#{at}", question, name, expected, fx, folder) for at, (question, expected, fx) in enumerate(questions))
    return items[:limit]


def _same(actual, expected, tolerance) -> bool:
    from engine.program.semantics import fold
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        try:
            return abs(float(actual) - float(expected)) <= tolerance
        except (TypeError, ValueError):
            return False
    return actual is not None and fold(str(actual)) == fold(str(expected))


def demo_grade(expected, fx, rows) -> bool:
    """A scalar is a 1 x 1 numeric answer within one cent (within the gate's FX tolerance for a conversion), a row set
    the expected rows in order (extra columns to the right ignored); an expected clarification is never an answer."""
    from tests.test_datasets import FX_TOLERANCE
    if expected is None or not rows:
        return False
    if isinstance(expected, (dict, list)):
        want = expected["rows"] if isinstance(expected, dict) else expected
        return len(rows) == len(want) and all(len(row) >= len(wanted) and all(_same(a, b, CENT) for a, b in zip(row, wanted))
                                              for row, wanted in zip(rows, want))
    if len(rows) != 1 or len(rows[0]) != 1:
        return False
    try:
        actual = float(rows[0][0])
    except (TypeError, ValueError):
        return False
    return math.isfinite(actual) and abs(actual - expected) <= (abs(expected) * FX_TOLERANCE if fx else CENT)


def maps_links(record: dict, database):
    """A dataset's links as build_maps.py recorded what production connected for it (maps/<dataset>.json): its routes
    and their mappings, entity columns, keys and money columns (engine/prepared.py RequestLinks). The snapshot's
    request database (its .main.sqlite, on ``database``) holds the bridges of its day, every routed column of a table
    in one "<table> connected to knowledgebase" told apart by a "column" field; each recorded column's rows are held as
    its mapping (engine/prepared.py replace_mapping), as a request database holds them now."""
    from engine.knowledge_bridges import KnowledgeBridgeMixin
    from engine.prepared import MAPPING_COLUMNS, MAPPING_KNOWLEDGEBASE, EntityLink, KeyLink, MoneyLink, PlaceLink, RequestLinks
    normalized = {table["name"]: table for table in record.get("normalized", [])}
    named = {table["upload"]: name for name, table in normalized.items()}

    def mapping(tab, column, world_type, bridge, entity_table=""):
        if not bridge or not database.has_table(bridge):
            return ""
        fields = ", ".join(f'"{field}"' for field in MAPPING_COLUMNS[MAPPING_KNOWLEDGEBASE])
        rows = database.connection.execute(f'SELECT {fields} FROM main."{bridge}" WHERE "column" = ?', (column,)).fetchall()
        target = KnowledgeBridgeMixin.KB_TARGETS.get(world_type, (entity_table or str(world_type)[:63], "qid"))
        return database.replace_mapping(named[tab], column, *target, MAPPING_KNOWLEDGEBASE, rows)

    places = tuple(PlaceLink(r["upload"], r["column"], r["column_index"], r["world_type"],
                             mapping(r["upload"], r["column"], r["world_type"], r["bridge"] if r["bridged"] else ""),
                             r["bridged"], r["cells"], r["cells_matched"])
                   for r in record.get("routes", []))
    entities = tuple(EntityLink(e["upload"], e["column"], e["column_index"], e.get("label") or "", e.get("entity_table", ""),
                                mapping(e["upload"], e["column"], e.get("label") or "", e.get("bridge", "") if e["bridged"] else "",
                                        e.get("entity_table", "")),
                                e["routed_as_place"], e["bridged"], e["cells_matched"], e["has_country"]) for e in record.get("entity_columns", []))
    keys = []
    for fk in record.get("links_between_uploads", []):
        source, target = normalized.get(fk.get("from_table")), normalized.get(fk.get("to_table"))
        if (source and target and isinstance(fk.get("from_col"), str) and isinstance(fk.get("to_col"), str)
                and fk["from_col"] in source["columns"] and fk["to_col"] in target["columns"]):
            keys.append(KeyLink(source["upload"], fk["from_col"], source["columns"].index(fk["from_col"]),
                                target["upload"], fk["to_col"], target["columns"].index(fk["to_col"])))
    money = tuple(MoneyLink(c["upload"], c["currency_index"], c["date_index"], tuple(m["column_index"] for m in c["measures"]),
                            tuple(c["rate_columns"]), c["as_of"]) for c in record.get("conversions", []))
    return RequestLinks({upload["name"]: tuple(upload["columns"]) for upload in record["uploads"]}, places, entities, tuple(keys), money)


class DemoRequests:
    """Each demo question as a served request reads it: its own request database (engine/prepared.py
    request_database, the knowledgebase's base image attached), the world layer's links registered on it
    (engine/knowledge_bridges.py link_request, as engine/knowledge.py registers them), then the one own-data selection
    over the dataset's tables as the gate sends them, the request open until the caller has read the answer as served
    (select). The convert question's currency is recorded per question.

    With ``maps`` (the request databases production built for the demo on 2026-11-18, which demo25 read: build_maps.py's
    maps/<dataset>.json with its .main.sqlite bridges, read as mappings, and .kb.sqlite knowledgebase part), each question's database
    holds that snapshot and its links are the recorded ones: the same selection, on the measurement's own inputs, so the
    knowledgebase's changes since (a day's exchange rate published after the snapshot) do not enter."""

    def __init__(self, maps: Path | None = None):
        import engine.program.answer as answer_module
        self.maps = maps
        if maps is None:
            from engine.knowledge_query import KnowledgeQuery
            self.world = KnowledgeQuery()
        else:
            self.world = TableQuery()
        self.tables = {}
        self.converted = None
        held = answer_module.convert_target

        def recorded(*args, **kwargs):
            self.converted = held(*args, **kwargs)
            return self.converted
        answer_module.convert_target = recorded

    def select(self, item: DemoItem, request: contextlib.ExitStack):
        """The question's selection, its request open on ``request`` (the caller's) until the caller closes it: the
        selection's tables are on the request's database, and the replay runs the pick on them as serving runs it once
        the selection is made (served_answer). A request closed here left every demo answer's served rows unread."""
        import tests.test_datasets as gate
        from engine.prepared import request_database
        from engine.relations import request_memo
        from engine.request_state import request_scope
        if item.book not in self.tables:
            self.tables[item.book] = gate._tables(item.folder)
        self.converted = None
        if self.maps is not None:
            record = json.loads((self.maps / f"{item.book}.json").read_text(encoding="utf-8"))
            database = request.enter_context(scratch_database())
            database.connection.deserialize((self.maps / f"{item.book}.main.sqlite").read_bytes())
            database.connection.deserialize((self.maps / f"{item.book}.kb.sqlite").read_bytes(), name="knowledgebase")
            database.link_with(lambda _tables: maps_links(record, database))
            return self.world.select_query(item.question, normalize_tables(self.tables[item.book]))
        for scope in (request_scope(), request_memo(), request_database()):
            request.enter_context(scope)
        self.world.begin_request()
        request.callback(self.world.end_request)
        self.world.link_request(DEMO_AS_OF)
        return self.world.select_query(item.question, normalize_tables(self.tables[item.book]))


def fitted_on() -> dict:
    """{set: the hash of its decisions} for each set the mark formula in place was fitted on (its provenance, written
    by training/marks/fit.py: ``sets``, and from 2026-12-25 ``fitted_on``); None for a set of a formula fitted before,
    whose provenance names its sets and not their decisions."""
    from engine.program import mark
    provenance = json.loads(mark.MARK.read_text(encoding="utf-8"))["provenance"]
    hashes = provenance.get("fitted_on") or {}
    return {name: hashes.get(name) for name in provenance["sets"]}


def check_sqlite() -> None:
    """Refuse a replay on a SQLite that sums otherwise than production's (COMPENSATED_SUM): its bodies would miss the
    recorded answers, or record ones production never sends, and the counts would not say why."""
    if sqlite3.sqlite_version_info < COMPENSATED_SUM:
        need = ".".join(map(str, COMPENSATED_SUM))
        raise SystemExit(f"this Python's SQLite is {sqlite3.sqlite_version}, which adds SUM, TOTAL and AVG without "
                         f"compensation; production's (3.46.1) and the recordings' sum from {need} on, so a sum's last "
                         f"digits, and with them the request bodies, would differ. Replay with a Python whose "
                         f"sqlite3.sqlite_version is {need} or later.")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sets", default=",".join(SETS))
    parser.add_argument("--limit", type=int)
    parser.add_argument("--ids", type=lambda text: set(text.split(",")), default=set(),
                        help="only these questions, comma-separated ('FD-0278,FD-0279'): a measurement of them, not parity")
    parser.add_argument("--tag", default="parity")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--resume", action="store_true", help="skip questions already measured, asking every miss and error again "
                                                               "(the stock reader's history then differs)")
    parser.add_argument("--upload", nargs="?", const="web", choices=("web", "sidebar"),
                        help="each workbook as a client sends it: the browser importer's CSV of each worksheet (a new measurement, not parity). "
                             "web (default): a workbook file as the web upload reads it; sidebar: as the Sheets sidebar reads it, the tab in view first, eight tabs a read")
    parser.add_argument("--unstyled", action="store_true", help="each tab whole but with no row styles, as a client that parses the file could send it today (a new measurement, not parity)")
    parser.add_argument("--record", action="store_true", help="a body the recorded answers lack is sent to the Decisions API and kept in regress/sets/calls")
    parser.add_argument("--keep", action="store_true", help="the run's records become each measured set's reference (a kept change)")
    parser.add_argument("--gate", type=Path, help="with --keep, where the engine's files differ from HEAD's: the keep gate's record for these files "
                                                  "(python -m regress.run_public --gate; a change is kept only on questions never read)")
    parser.add_argument("--demo-maps", type=Path, nargs="?", const=DEMO_MAPS, help="the demo set on the request databases built for it on 2026-11-18 (default regress/sets/demo_maps)")
    parser.add_argument("--retry", action="store_true", help="retry each erred question as serving does; the retry model's answers are kept in regress/sets/retry_calls")
    parser.add_argument("--served", action="store_true", help="each question through the served entry and the retry its mark owes (a new measurement, not parity; needs a live Postgres)")
    parser.add_argument("--stages", action="store_true", help="each question's first losing stage, first and default (STAGES), with its evidence: the edit pair "
                                                               "and the recalculated formula on fresh dev, the deep decode where no listed answer is right; the replay's parity is untouched")
    parser.add_argument("--taught", help="with --stages: the taught run (regress/run_public.py --system taught) whose readings class an unbuilt question")
    parser.add_argument("--stages-against", metavar="TAG", help="with --stages: the paired stages and wins and losses against an earlier --stages run's records")
    args = parser.parse_args()
    check_sqlite()
    names = args.sets.split(",")
    if any(name not in SETS + WALLED for name in names):
        raise SystemExit(f"sets are {SETS + WALLED}")
    walled = [name for name in names if name in WALLED]
    if walled and (args.keep or args.ids or args.stages or args.served):
        raise SystemExit(f"{', '.join(walled)} is read for its counts alone: it is held to no reference (no --keep), and no question of it "
                         "is chosen (--ids), diagnosed (--stages) or asked through the served entry (--served)")
    if args.keep and (args.limit or args.resume or args.ids):
        raise SystemExit("a reference is a whole set measured in one run: --keep takes no --limit, --ids or --resume")
    args.kept_on = (None, None)
    if args.keep:     # a change to the engine is kept only by the keep gate (regress/run_public.py gate), never by these sets
        import regress.run_public as public
        folder = (SERVED_UPLOAD[args.upload] if args.upload else SERVED) if args.served else REFERENCE
        for name in names:
            args.kept_on = (public.check_gate(args.gate, ROOT, kept_on(name, folder)), args.gate)
    if args.served and ("demo" in names or args.demo_maps):
        raise SystemExit("--served measures the dev sets (the demo gate's served run is tests.test_datasets)")
    if args.upload and "demo" in names:
        raise SystemExit("--upload measures the dev sets: the demo gate's datasets are read as uploaded already")
    if (args.upload or args.unstyled) and args.keep and not (args.served and args.upload):
        raise SystemExit("--upload and --unstyled are no parity runs: their records are no reference")
    if args.upload and args.unstyled:
        raise SystemExit("--upload sends no sheet to leave the styles out of: take one of --upload and --unstyled")
    if (args.taught or args.stages_against) and not args.stages:
        raise SystemExit("--taught and --stages-against read a --stages run")
    if args.stages and (args.served or "demo" in names):
        raise SystemExit("--stages measures the dev sets' replay (no --served, no demo)")
    vectors = eval_sets.use_vector_source(args.threads, live=args.record or args.served)     # as the Decisions replay: none live unless recording
    out = ROOT / "regress" / "results" / "dev_decisions" / args.tag
    out.mkdir(parents=True, exist_ok=True)
    # one batch per process: the sets of one tag run in parallel processes, and two appending to one file interleave
    batch = f"{datetime.date.today().isoformat()}-{args.tag}-{'_'.join(args.sets.split(','))}-{os.getpid()}"
    replay = Replay(eval_sets.CallStore(eval_sets.CALLS, batch), out / "misses", args.record or args.served)
    llm.DECISIONS_TRANSPORT = replay
    query_replay = None
    if args.retry or args.served:
        query_replay = QueryReplay(eval_sets.CallStore(RETRY_CALLS, batch), out / "misses", args.record or args.served)
        llm.QUERY_TRANSPORT = query_replay
    if args.served:
        totals = served_run(names, args, out, replay, query_replay)
        (out / f"served_{'_'.join(names)}.json").write_bytes((json.dumps(totals, indent=1) + "\n").encode("utf-8"))
        if vectors is not None:
            print(f"vectors read live: {vectors.read_live}", flush=True)
        return 0 if all(counts["whole"] for counts in totals.values()) else 1
    planner = TableQuery()
    totals, keeps, refused = {}, [], []
    demo = DemoRequests(args.demo_maps) if "demo" in names else None
    observed = Observed()
    if args.stages:
        stack_observed = contextlib.ExitStack()
        stack_observed.enter_context(observed)
    for name in names:
        items = chosen(demo_items(args.limit) if name == "demo" else items_of(name, args.limit), args.ids)
        held = {} if name in WALLED else reference(name)
        target = out / f"{name}.jsonl"
        measured = []
        if args.resume and target.exists():     # what a resumed read keeps, as --served's (asked_again): a miss or an error is asked again
            raw = target.read_text(encoding="utf-8")
            recorded = known([json.loads(line) for line in raw.splitlines() if line.strip()], target)
            measured = asked_again(recorded)
            if len(measured) != len(recorded):     # the file as it was is kept beside, never overwritten
                prior = target.with_name(f"{target.stem}.{time.strftime('%Y%m%dT%H%M%S')}.prior.jsonl")
                prior.write_bytes(raw.encode("utf-8"))
                print(f"{name}: {len(recorded) - len(measured)} recorded rows are asked again (misses, errors, repeats); the file as it was: {prior}", flush=True)
        done = {row["id"] for row in measured}
        counts = {"n": 0, "misses": 0, "errors": 0, "mismatches": 0, "labels": {}, "reference_labels": {}, "levels": {}}
        for row in measured:     # a resumed read totals every row of the set, each compared with this run's reference
            compare(row, held, name)
            tally(counts, row)
        started = time.time()
        book, tables = None, None
        request = contextlib.ExitStack()
        with request, open(target, "w", encoding="utf-8", newline="\n") as sink:
            for row in measured:
                sink.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            sink.flush()
            for at, item in enumerate(items):
                if item.id in done:
                    continue
                replay.used = []
                clock = time.perf_counter()
                row = {"id": item.id, "set": name, "miss": None, "error": None}
                selection = None
                observed.clear()
                try:
                    if name == "demo":
                        request.close()     # each demo question is a request of its own
                        selection = demo.select(item, request)
                        row["convert_to"] = demo.converted
                    else:
                        if workbook_key(item, upload_of(name, args)) != book:
                            book, tables = None, None
                            request.close()
                            tables = tables_of(item, upload_of(name, args), args.unstyled)
                            database = request.enter_context(scratch_database())
                            if name == "dated":
                                link_tables(database, planner)     # its tables connect by their keys, as a served request's do
                            book = workbook_key(item, upload_of(name, args))
                        database.active_sheet = in_view(item, upload_of(name, args), tables)     # each question's own tab in view
                        selection = planner.select_query(item.question, tables)
                    row.update(selection_row(item, selection))
                    if query_replay is not None and row["kind"] == ERRED and name != "demo":
                        row["retry"] = retry_row(planner, item, selection, database.active_sheet)
                except ReplayMiss as miss:
                    book, tables = None, None
                    request.close()
                    row.update(kind=None, label=None, miss=str(miss), listed_answer=None, choose_p=None, pick=None, listed_right=None)
                except Exception as error:     # Keep the error for diagnostics and resume, without inventing a response.
                    book, tables = None, None
                    request.close()
                    row.update(kind=None, label=None, error=f"{type(error).__name__}: {str(error)[:160]}",
                               listed_answer=None, choose_p=None, pick=None, listed_right=None)
                row["calls"] = sorted(replay.used)     # the calls beside the reading call finish in any order
                row["seconds"] = round(time.perf_counter() - clock, 3)
                if args.stages:
                    try:
                        staged(item, name, selection, row, observed, args.taught)
                    except ReplayMiss as miss:     # a retry body or a reading the store lacks: the stage is unmeasured
                        row.update(stage="unmeasured", stage_detail=f"miss {miss}", default_stage="unmeasured", default_detail="")
                compare(row, held, name)
                differs = row["differs"]
                tally(counts, row)
                sink.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                sink.flush()
                measured.append(row)
                if row["miss"] is not None and name not in WALLED:     # a walled set's misses are counted, none named
                    print(f"MISS {name} {item.id}: {row['miss']} (body in {out / 'misses'})", flush=True)
                elif differs:
                    print(f"MISMATCH {name} {item.id}: {'; '.join(differs)}", flush=True)
                if (at + 1) % 25 == 0:
                    print(f"{name} {at + 1}/{len(items)} {round(time.time() - started)}s misses {counts['misses']} mismatches {counts['mismatches']}", flush=True)
        counts["seconds"] = round(time.time() - started, 1)
        read = whole(measured, items)
        counts.update(whole=read["whole"], missing=read["missing"], repeated=read["repeated"], outside=read["outside"])
        counts["gate"] = gate(measured, held)
        counts["measured"] = sum(counts["labels"].values())
        counts["environment"] = {"python": sys.version.split()[0]}
        for package in ("numpy", "pandas", "openpyxl", "pyarrow"):
            version = getattr(sys.modules.get(package), "__version__", None)
            if version:
                counts["environment"][package] = version
        if query_replay is not None:
            counts["retry_tokens_sent"] = list(query_replay.tokens)
            counts["retry_owed"] = transitions((pick_right(row), retried_right(pick_right(row), row["retry"]["outcome"]))
                                               for row in measured if row.get("retry") and row.get("miss") is None and row.get("error") is None)
        if args.stages:
            counts["stages"] = stage_counts(measured, items)
            if args.stages_against:
                earlier = out.parent / args.stages_against / f"{name}.jsonl"
                theirs = {row["id"]: row for row in map(json.loads, filter(str.strip, earlier.read_text(encoding="utf-8").splitlines()))}
                counts["stage_pairs"] = {field: stage_matrix(measured, theirs, field) for field in ("stage", "default_stage")}
        totals[name] = counts
        print(json.dumps({"set": name, **counts}), flush=True)
        if args.keep and (counts["misses"] or counts["errors"] or not counts["whole"]):     # the sets after it are still measured; this one is run again
            print(f"NOT kept {name}'s reference: a reference is a whole set measured in one run with no miss and no error "
                  f"({counts['n']} questions, {counts['misses']} misses, {counts['errors']} errors here)", flush=True)
            refused.append(name)
        elif args.keep and (owed := refit_owed(name, measured, held, fitted_on())):
            print(f"NOT kept {name}'s reference: {owed}", flush=True)
            refused.append(name)
        elif args.keep:
            keeps.append((name, measured, REFERENCE, KEPT, args.kept_on))
    if args.stages:
        stack_observed.close()
    if args.keep:
        keep_generation(keeps, refused)
    (out / f"summary_{'_'.join(names)}.json").write_bytes((json.dumps(totals, indent=1) + "\n").encode("utf-8"))
    if vectors is not None:
        print(f"vectors read live: {vectors.read_live}", flush=True)
    clean = all(counts["misses"] == 0 and counts["mismatches"] == 0 and counts["errors"] == 0 and counts["whole"] for counts in totals.values())
    if len(walled) == len(names):     # nothing here was held to a reference: the run says whether it is whole, never parity
        print("answered whole (held to no reference)" if clean else "NOT whole", flush=True)
    else:
        print("parity" if clean else "NOT at parity", flush=True)
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
