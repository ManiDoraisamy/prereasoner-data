"""The dev replay: the Decisions path through the one own-data selection on the 1,040 dev questions (messy dev, the
WikiTableQuestions dev sample, DataBench dev and our fresh dev set; regress/eval_sets.py loads them) and the demo gate's
91 questions, each held to its measured reference. No frozen set is read.

Every question runs through engine/tables.py TableQuery.select_query (no active sheet) on the request tables of its
workbook, each table's grid the tab its loader built; engine.llm.DECISIONS_TRANSPORT is replaced by a replay of the
recorded answers (regress/sets/calls, keyed by engine.llm.decision_hash): the API is never called, no key is read, and a
body the store does not hold is a miss, its body written to <out>/misses/<hash>.json for a diff. Each question is then
compared with its set's reference (regress/sets/dev_decisions/reference/<set>.jsonl.gz, the last kept measurement of
every question): the listed answers (answer hashes, in order), their grades, the choice probabilities, the served
label, any error and, on the demo set, the currency the convert question chose.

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
import contextvars
import csv
import functools
import hashlib
import io
import subprocess
import tempfile

import engine.llm as llm
import engine.sheet
from engine.prepared import scratch_database
from engine.program.answer import ANSWERED, ERRED, WARNED, observe_pool
from engine.program.execute import answered
from engine.program.closed import answer_key
from engine.tables import LIKELY_WRONG, TableQuery, level_of, normalize_tables
from regress import eval_sets

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = eval_sets.SETS / "dev_decisions" / "reference"
SERVED = eval_sets.SETS / "dev_decisions" / "served"
# --served --upload --keep: the served records as a client sends each workbook, by the client (web, sidebar)
SERVED_UPLOAD = {way: eval_sets.SETS / "dev_decisions" / f"served_upload_{way}" for way in ("web", "sidebar")}
DEMO_MAPS = eval_sets.SETS / "demo_maps"
RETRY_CALLS = eval_sets.SETS / "retry_calls"
SETS = ("messy", "wtq", "databench", "freshdev", "demo")
# The fields of a record that the reference keeps (its timing and comparison are the run's own)
KEPT = ("id", "set", "kind", "label", "mark", "listed", "listed_answer", "listed_right", "choose_p", "pick", "read_as", "error", "miss", "convert_to", "calls", "level")
# The fields of a served record that are kept (--served --keep)
SERVED_KEPT = ("id", "set", "route", "level", "confidence", "first", "first_right", "first_by_key", "final", "final_right", "final_by_key", "final_route", "retried",
               "yes_no", "first_rows", "final_rows", "read_as", "why", "calls", "clicked", "clicked_right", "clicked_rows")
SERVED_ROWS, SERVED_CELLS, SERVED_CHARS = 5, 6, 80     # the answer's first rows a served record keeps: enough to re-grade it without a replay
DEMO_AS_OF = "2026-11-18"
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


def retry_row(planner, item, selection) -> dict:
    """Serving's retry of an erred question (engine/retry.py over the workbook its selection read, as
    TableQuery.serve retries it), graded: right, wrong, unanswerable (the model says the sheet cannot answer it) or
    failed (no query ran)."""
    from engine.retry import KEEP_FIRST, retry, source_requirements, workbook_tables

    at = selection.selected if selection.selected is not None else selection.erred
    required = (source_requirements(selection.catalog, selection.programs[at], selection.rows[at],
                                    selection.pool[at].named_trace) if at is not None else None)
    retried = retry(item.question, workbook_tables(selection.catalog), planner.guard, requirements=required)
    outcome = ("right" if graded(item, retried.rows) else "wrong") if retried.answered and not retried.empty else (
        "unanswerable" if not retried.answerable else "failed")
    return {"outcome": outcome, "source_checked": required is not None, "preserved": retried.error == KEEP_FIRST,
            "sql": retried.sql, "reason": retried.reason, "error": retried.error,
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
UPLOADS = {"freshdev": "file", "messy": "grids", "wtq": "csv", "databench": "csv"}
# --upload sidebar: a workbook file as the Google Sheets sidebar sends it, read by the add-on's own code
# (sheets-addon/Code.js, run by regress/upload_sheets.js): its visible tabs that hold rows, the tab in view first, as many
# as one read holds, a tab past the worksheet limits trimmed to its filled cells or left out, where the web upload
# refuses a workbook of more worksheets than that or with one too large. The tab in view is the tab the question was
# written on (eval_sets.fresh_tab).
UPLOAD_JS = Path(__file__).with_name("upload_sheets.js")


def in_view(item, upload: str | None) -> str | None:
    """The tab a client names as in view for the item's question (the engine's active_sheet), as the product sends it:
    under --upload sidebar, the tab the question was written on (eval_sets.fresh_tab), which the Sheets sidebar sends
    as its active sheet and first (uploaded_tables "sidebar"), named as engine/server.py names the sent tables
    (table_name). None for a client that names no tab (the web page's file upload, "file"; the CSV and grid
    uploads), for the workbook read whole, and for a set that records no tab (messy, WikiTableQuestions, DataBench,
    the demo): the engine then receives no active-sheet hint, as it does for that client. A replay never states a tab the product would not (the Accuracy review, 2026-12-17). Before 2026-12-17 a
    served sidebar read named it only by sending that tab first: regress/live_schema.py served opened its request
    database with no active_sheet, and KnowledgeReasoner.serve's nested one kept it."""
    from engine.tables import table_name
    if upload != "sidebar" or item.id.split("/", 1)[0] not in eval_sets.FRESH_ROOTS:
        return None
    tab = eval_sets.fresh_tab(item)
    return table_name(tab) if tab else None


def workbook_key(item, upload: str | None):
    """What a replay holds a workbook's request tables by: the workbook, and under the sidebar's way the tab in view."""
    return (item.book, eval_sets.fresh_tab(item)) if upload == "sidebar" else item.book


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
    path = eval_sets.fresh_file(item) if how in ("file", "sidebar") else None
    if path is not None and path.suffix.lower() == ".csv":
        sheets = ((path.stem, path.read_bytes().decode("utf-8-sig", errors="replace"), None),)
    elif how == "file":
        held = _imported("file", str(path))
        sheets = held if len(held) > 1 else tuple((path.stem, text, record) for _name, text, record in held)
    elif how in ("grids", "sidebar"):
        # the sidebar's: every tab and the one in view, for the add-on's own plan and read (regress/upload_sheets.js)
        body = json.dumps({"tabs": tabs, "inView": eval_sets.fresh_tab(item)} if how == "sidebar" else tabs, ensure_ascii=False, sort_keys=True)
        source = Path(tempfile.gettempdir()) / f"upload-{how}-{hashlib.sha256(body.encode('utf-8')).hexdigest()[:20]}.json"
        if not source.exists():
            source.write_text(body, encoding="utf-8")
        sheets = _imported(how, str(source))
    else:
        sheets = tuple((tab["name"], csv_text([list(row) for row in tab.get("rows") or ()]), None) for tab in tabs if tab.get("rows"))
    return sent_tables(sheets)


def sent_tables(sheets) -> list[dict]:
    """The request tables engine/server.py makes of the sheets a client sends ((name, CSV text, import record) each),
    through its own checks: validate_tables (the request's characters) and, once each is read (sheet_table),
    upload_limit_error (its columns, the workbook's cells). A client sends a CSV file as its text, checked by no
    importer, so these are the limits a person meets with it: the dev replay sent such text to the served entry
    unchecked, and fresh dev's Seattle bicycle counter (122,675 rows) was answered where the engine refused it
    (2026-12-10; the cell limit governs a tab's rows since 2026-12-16). Raises UploadRefused with what the engine
    says, the table's name quoted."""
    from engine.request_validation import RequestValidationError, upload_limit_error, validate_tables
    from engine.server import sheet_table
    try:
        from engine.request_limits import JSONBodyError, workbook_body
        from engine.tables import check_sheet_sizes
        payload = [{"name": name, "data": text, "import": record} for name, text, record in sheets]
        sent = validate_tables(payload)
        workbook_body({"id": "", "question": "", "tables": payload})
        check_sheet_sizes(sent)
    except (RequestValidationError, JSONBodyError) as error:
        raise UploadRefused(str(error)) from None
    tables = [sheet_table(sheet) for sheet in sent]
    refused = upload_limit_error(tables)
    if refused:
        name = next((table["name"] for table in tables if refused.startswith(f"{table['name']} ")), None)
        raise UploadRefused(f"“{name}”{refused[len(name):]}" if name else refused)
    return tables


def upload_of(name: str, args) -> str | None:
    """The way set ``name``'s workbooks are uploaded under the run's --upload: UPLOADS, a workbook file under --upload
    sidebar as the sidebar reads it."""
    if not args.upload:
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


def selection_row(item, selection) -> dict:
    """A plain replay's record of the selection the engine made for ``item``: its kind, mark and label, every listed
    answer and its grade, the choice's own probabilities, and ``pick``, the listed candidate the selection served (the
    answered or warned one, or an erred answer's first answer: shown at once, before its retry), saved from the
    selection itself and graded by pick_right; None when nothing is listed."""
    shown = selection.selected if selection.selected is not None else selection.erred
    rows = selection.answer(shown) if shown is not None else ()
    kind = kind_of(selection)
    return dict(kind=kind, level=level_of(selection), label=label_of(kind, graded(item, rows)), mark=selection.confidence,
                listed=len(selection.rows), listed_answer=[answer_key(listed) for listed in selection.rows],
                listed_right=[graded(item, selection.answer(at)) for at in range(len(selection.rows))],
                choose_p=selection.probabilities, pick=shown, read_as=selection.pool[shown].evidence[0] if shown is not None else "")


def _satisfies(value, specification):
    """Match authored structural requirements, including all operands of a conjunction.
    Ordered arrays are exact. Object keys not specified by the reviewer are unconstrained."""
    if isinstance(specification, dict):
        if not isinstance(value, dict):
            return False
        # These predicates compare the folded spelling by definition. Never fold a
        # column identity, displayed value or case-sensitive distinct operand.
        from engine.program.semantics import fold
        def semantic_operand(key, operand):
            if value.get("type") == "OneOf" and key == "values" and isinstance(operand, list):
                return [fold(v) if isinstance(v, str) else v for v in operand]
            if value.get("type") in ("Equals", "NotEquals") and key == "value" and isinstance(operand, str):
                return fold(operand)
            return operand
        return all(key in value and _satisfies(semantic_operand(key, value[key]), semantic_operand(key, expected))
                   for key, expected in specification.items())
    if isinstance(specification, list):
        return isinstance(value, list) and len(specification) == len(value) and all(
            _satisfies(actual, expected) for actual, expected in zip(value, specification))
    if isinstance(value, bool) or isinstance(specification, bool):
        return value is specification
    return value == specification


def _variant_tables(tables, changes):
    """Apply a declarative, development-only edit to independent source and planner rows.
    Require explicit physical grid coordinates for a sheet with titles or interior gaps."""
    from copy import deepcopy
    from engine.tables import sheet_cell
    altered = deepcopy(tables)
    for edit in changes:
        if "sheet" in edit:
            matches = [t for t in altered if t.get("grid", {}).get("name", "").strip() == edit["sheet"].strip()]
            if len(matches) != 1:
                raise ValueError("the edited source must identify one sheet")
            table = matches[0]
        else:
            table = altered[edit["table"]]
        # Structured sources can share planner and grid lists. Separate them before editing.
        table["rows"] = [list(row) for row in table["rows"]]
        table["columns"] = list(table["columns"])
        grid = table["grid"]["rows"] = [list(row) for row in table["grid"]["rows"]]
        if "row_order" in edit:
            size = len(table["rows"])
            if (len(grid) != size + 1 or table.get("import")
                    or any(table["grid"].get(key) for key in ("rowIndents", "merges", "styles", "cells"))):
                raise ValueError("row permutations require a flat sheet without physical annotations")
            order = edit["row_order"]
            if order == "reverse":
                order = list(reversed(range(size)))
            if (not isinstance(order, list) or not all(type(at) is int for at in order)
                    or sorted(order) != list(range(size))):
                raise ValueError("row order must be a permutation")
            table["rows"] = [table["rows"][n] for n in order]
            grid[1:] = [grid[n + 1] for n in order]
        elif "append" in edit or "append_constant" in edit:
            values = edit["append"] if "append" in edit else [edit["append_constant"]] * len(table["rows"])
            if len(values) != len(table["rows"]) or len(grid) != len(values) + 1:
                raise ValueError("an extra column needs one value per data row on a flat sheet")
            table["columns"].append(edit["name"])
            grid[0].append(edit["name"])
            for index, value in enumerate(values):
                table["rows"][index].append(value)
                grid[index + 1].append(sheet_cell(value))
        elif "rename" in edit:
            column = edit["column"]
            table["columns"][column] = edit["rename"]
            grid[edit.get("header", 0)][column] = edit["rename"]
        else:
            row, column = edit["row"], edit["column"]
            if "grid_row" in edit and "sheet" in edit:
                # A loader may keep an introductory title or a blank physical row.
                # A stale address must fail instead of updating an accidental match.
                if type(edit["grid_row"]) is not int or edit["grid_row"] < 1:
                    raise ValueError("source row must be a physical data line")
            if "grid_row" not in edit and len(grid) != len(table["rows"]) + 1:
                raise ValueError("give the physical row of a non-flat sheet")
            physical = edit.get("grid_row", row + 1)
            if grid[physical][column] != edit["before"]:
                raise ValueError("the declared original cell is stale")
            if row < 0 or physical < 0 or column < 0 or sheet_cell(table["rows"][row][column]) != edit["before"]:
                raise ValueError("the declared planner cell is stale")
            table["rows"][row][column] = edit["after"]
            grid[physical][column] = sheet_cell(edit["after"])
    return altered


def _same_rows(actual, expected, tolerance):
    return len(actual) == len(expected) and all(
        len(left) == len(right) and all((a is None and b is None) or _same(a, b, tolerance)
                                        for a, b in zip(left, right))
        for left, right in zip(actual, expected))


def _emitted_rows_agree(emitted, picked):
    """The dual runner writes exact decimals as strings. Compare to the typed SQLite
    cell only when it is numeric. Allow one representable float step for accumulation."""
    from decimal import Decimal
    from engine.numeric import DecimalText

    def same(a, b):
        if type(b) not in (int, float):
            return type(a) is type(b) and a == b
        if isinstance(a, DecimalText):
            number = a.decimal
        elif type(a) in (int, float):
            number = Decimal(str(a))
        else:
            return False  # an ordinary string is still a label even when all its characters are digits
        if not number.is_finite() or (type(b) is float and not math.isfinite(b)):
            return False
        if type(b) is int or (b.is_integer() and number == number.to_integral_value()):
            return number == Decimal(str(b))
        return abs(number - Decimal(str(b))) <= Decimal.from_float(math.ulp(b))

    return len(emitted) == len(picked) and all(len(left) == len(right) and all(
        same(a, b) for a, b in zip(left, right)) for left, right in zip(emitted, picked))


def _execution_evidence(selection, pick):
    from engine.program.execute import run_dual
    from engine.program.language import tables_of
    from engine.program.output import cells_used, formula, read_as
    if pick is None:
        return {"emitters": "no_pick"}
    program, catalog = selection.programs[pick], selection.catalog
    expression = formula(program, selection.tables)
    used = cells_used(program, selection.tables, selection.rows[pick])
    result = {"formula": expression, "sources": len(used),
              "source_constraint": (selection.pool[pick].named_trace or {}).get("source_constraint"),
              "source_digest": hashlib.sha256(json.dumps(used).encode()).hexdigest(),
              "explanation_consistent": selection.pool[pick].evidence[0] == read_as(program, catalog)}
    if sum(len(catalog.table(name).lines) for name in tables_of(program)) > 10000:
        result["emitters"] = "above_verification_limit"
    else:
        dual = run_dual(program, selection.tables)
        result["emitters"] = "agree"
        result["served_parity"] = "agree" if _emitted_rows_agree(dual.rows, selection.rows[pick]) else "disagree"
    return result


def _workbook_evidence(report, inputs, result, case):
    source = hashlib.sha256()
    for chunk in json.JSONEncoder(sort_keys=True, default=str).iterencode([table["grid"] for table in inputs]):
        source.update(chunk.encode())
    report["input_digest"] = source.hexdigest()
    workbook = case.get("workbook")
    report["workbook"] = "unmeasured"
    if workbook and report.get("formula") and all(workbook.get(k) == report[k]
            for k in ("formula", "source_digest", "input_digest")):
        report["workbook"] = "agree" if _same_rows(result, workbook["rows"], case.get("tolerance", 0)) else "disagree"


def variant_runner():
    """Capture the runner context before it binds a request to the original workbook.
    Nested scratch_database calls reuse that request, which accepts just one workbook.
    Restore all other context (including recording limits) for independent variant calls."""
    from engine.prepared import current_database
    if current_database() is not None:
        raise RuntimeError("create the development audit outside the workbook request")
    context = contextvars.copy_context()
    return lambda *args: context.copy().run(variant_evidence, *args)


def variant_evidence(planner, item, tables, active, contract):
    """Only the production selection reads a variant. Expected values are independently supplied.
    A cache miss or unavailable spreadsheet calculation is never counted as a pass."""
    reports = []
    for case in contract.get("variants", ()):
        report = {"case": case["name"]}
        reports.append(report)
        try:
            changed = _variant_tables(tables, case.get("edits", ()))
            order = case.get("order", list(range(len(changed))))
            if not all(type(n) is int for n in order) or sorted(order) != list(range(len(changed))):
                raise ValueError("tab order must be a permutation")
            inputs = [changed[n] for n in order]
            with scratch_database() as db, observe_pool() as pool:
                # Indices refer to the source before permutation, like physical edits.
                sheet = case.get("active_index")
                if sheet is not None and (type(sheet) is not int or not 0 <= sheet < len(changed)):
                    raise ValueError("active_index must refer to an original sheet")
                db.active_sheet = changed[sheet]["name"] if sheet is not None else (active if "active_index" not in case else None)
                report["active_sheet"] = db.active_sheet
                choice = planner.select_query(case.get("question", item.question), inputs)
                at = choice.selected if choice.selected is not None else choice.erred
                result = choice.answer(at) if at is not None else ()
                report.update(calculation_status(pool, {**contract, **case}), **_execution_evidence(choice, at))
                report["answer_right"] = at is not None and _same_rows(result, case["expected"], case.get("tolerance", 0))
                # Workbook output must be independently recalculated for this exact formula AND source.
                _workbook_evidence(report, inputs, result, case)
        except ReplayMiss:
            report["stage"] = "choice_unmeasured"
        except Exception as exc:
            report.update(stage="error", error=type(exc).__name__, detail=str(exc)[:160])
    return reports


def calculation_status(pool, contract):
    """The earliest observed loss of a predeclared calculation. An answer match is never its own oracle."""
    from engine.program.language import semantic_program
    if not contract:
        return {"stage": "unreviewed"}
    if "program" not in contract or not contract["program"].get("type"):
        raise ValueError("calculation contracts require at least a typed root")
    if not pool.get("search"):
        return {"stage": "unmeasured"}
    def satisfies(program):
        tree = semantic_program(program)["program"]
        return _satisfies(tree, contract["program"]) and not any(
            _satisfies(tree, excluded) for excluded in contract.get("exclude", []))
    missing = [key for key in contract.get("bindings", ()) if pool["interpreted"].get(key, 0) <= 0]
    if missing:
        return {"stage": "interpretation", "missing": missing}
    if not any(satisfies(scored.program) for scored in pool["search"].programs):
        if any(satisfies(p) for p in getattr(pool["search"], "enumerated", ())):
            return {"stage": "canonicalization"}
        return {"stage": "construction_or_pruning"}
    found = [i for i, program in enumerate(pool["programs"]) if satisfies(program)]
    if not found:
        checked = [c for c in pool.get("checks", ()) if satisfies(c.scored.program)]
        if not checked:
            return {"stage": "verification_budget"}
        if not any(c.result and c.result.rows for c in checked):
            return {"stage": "execution"}
        return {"stage": "listing"}
    if "pick" not in pool:
        return {"stage": "choice_unmeasured", "intended": found}
    return {"stage": "selected" if pool["pick"] in found else "selection", "intended": found}


def pool_evidence(item, pool: dict) -> dict:
    """Independent of response availability. Program identities exclude prose and observed answers.
    Never promote a result match into a pick. The execution owner supplies the same displayed cell values
    as PoolSelection.answer. The catalog and the source rows stay out of the replay record."""
    if not pool:
        return {}
    ids, hits = [], []
    for at, (program, rows) in enumerate(zip(pool["programs"], pool["rows"], strict=True)):
        ids.append(hashlib.sha256(repr(program).encode("utf-8")).hexdigest())
        if graded(item, answered(program, rows, pool["catalog"])):
            hits.append(at)
    evidence = {"decoded": pool["decoded"], "verified": pool["verified"], "program_ids": ids, "matching_indices": hits}
    if "search" not in pool:
        return evidence
    from engine.program.language import semantic_program
    search = pool["search"]
    # Typed identity is insensitive to display edits and conjunction order. Keep the existing
    # literal digest for historical comparisons. No raw cells or workbook grids enter the trace.
    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                         separators=(",", ":"), default=str).encode()).hexdigest()

    def identity(program):
        return digest(semantic_program(program))

    ordered = [identity(p) for p in pool["programs"]]
    inspected = [{"id": identity(candidate.scored.program), "executed": candidate.result is not None,
                  "nonempty": bool(candidate.result and candidate.result.rows),
                  "evidence": [[fact.name, fact.holds] for fact in candidate.evidence]}
                 for candidate in pool["checks"]]
    picked = pool.get("pick")
    evidence["semantic_ids"] = ordered
    evidence["stages"] = {
        "reading": {"fields": pool["fields"], "options": pool["options"], "expected": pool["expected"],
                    "scores": pool["interpreted"], "source_constraint": pool.get("source_constraint"), "bindings": pool.get("bindings"), "excluded": pool.get("exclusions")},
        "construction": {"frames": search.frames, "space": search.candidates, "popped": search.pops,
                         "enumerated": [identity(p) for p in search.enumerated],
                         "ranked": [{"id": identity(item.program), "score": item.score,
                                     "terms": [term.record() for term in item.contributions]}
                                    for item in search.programs]},
        "verification": inspected,
        "alignment": [entry.record() for entry in pool["alignment"]],
        "offer_order": pool["offer_order"],
        "selection": {"available": "pick" in pool, "pick": picked, "runner_up": pool.get("runner_up"),
                      "raw": pool.get("choice"), "weighted": pool.get("weighted"),
                      "raw_group": pool.get("raw_group"), "group_changed": pool.get("group_changed"),
                      "adjustments": pool.get("adjustments"), "mark": pool.get("mark")},
        "executed": semantic_program(pool["programs"][picked]) if picked is not None else None,
    }
    return evidence


def items_of(name, limit):
    """A dev set's questions (regress/eval_sets.py), the reference's order."""
    with capturing():
        source = (eval_sets.messy() if name == "messy" else eval_sets.wtq_dev_sample() if name == "wtq"
                  else eval_sets.fresh_dev() if name == "freshdev" else eval_sets.databench("dev", max_rows=60000))
    return [item for item in source if item.label == "gold"][:limit]


def chosen(items, ids):
    """``items`` that --ids names (each by its id, 'fd/FD-0278', or its name in its set, 'FD-0278'); all without it."""
    return [item for item in items if not ids or item.id in ids or item.id.split("/", 1)[-1] in ids]


def graded(item, rows) -> bool:
    result = list(rows)
    return bool(result) and bool(item.grade(result) or (item.alternate is not None and item.alternate(result)))


def calibration(rows):
    """Fixed equal-width bins. Grade the actual first pick, including low-confidence
    picks. Report exclusions separately. This audit never fits a model or cuts."""
    import math
    bins = [{"lower": n / 10, "observations": 0, "right": 0, "sum": 0.} for n in range(10)]
    missing = unmarked = shown = wrong = 0
    squared = []
    for row in rows:
        if unmeasured(row):
            missing += 1
            continue
        # Legacy resumed records may predate the authoritative pick field.
        # Never reconstruct it from the choice probabilities.
        if row.get("pick") is None:
            unmarked += 1
            continue
        right = pick_right(row)
        if row.get("kind") == ANSWERED:
            shown += 1
            wrong += int(not right)
        p = row.get("mark")
        if p is None:
            unmarked += 1
            continue
        if type(p) not in (int, float) or not 0 <= p <= 1:
            raise ValueError("invalid confidence")
        cell = bins[min(int(p * 10), 9)]
        cell["observations"] += 1
        cell["right"] += int(right)
        cell["sum"] += p
        squared.append((p - int(right)) ** 2)
    n = len(squared)
    return dict(scored=n, unmeasured=missing, unmarked=unmarked, unwarned=shown, unwarned_wrong=wrong,
                precision=1 - wrong / shown if shown else None,
                coverage=shown / (n + unmarked) if n + unmarked else None,
                brier=math.fsum(squared) / n if n else None,
                ece=math.fsum(abs(b["sum"] - b["right"]) for b in bins) / n if n else None,
                bins=bins)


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
    return pick is not None and bool((row.get("listed_right") or [])[pick])


def gate(rows: list[dict], held: dict) -> dict:
    """A run against its reference on the same questions: built (some listed answer right), the engine's first answer
    right (pick_right: its own pick, whatever its mark), its wins and losses, and the unwarned wrong answers, each
    before and after."""
    counts = {"built": 0, "reference_built": 0, "pick": 0, "reference_pick": 0, "wins": 0, "losses": 0, "unwarned_wrong": 0, "reference_unwarned_wrong": 0}
    counts.update(paired=0, both_right=0, both_wrong=0, unknown=0, no_reference=0, prior_right_unknown=0,
                  pools_measured=0, pools_matching=0, missing_choice_with_match=0)
    for row in rows:
        evidence = row.get("pool")
        if evidence is not None or not unmeasured(row):
            match = bool(evidence["matching_indices"]) if evidence is not None else any(row.get("listed_right") or [])
            counts["pools_measured"] += 1
            counts["pools_matching"] += match
            counts["missing_choice_with_match"] += match and row.get("miss") is not None and row.get("pick") is None
        theirs = held.get(row["id"])
        if theirs is None:
            counts["no_reference"] += 1
            continue
        if unmeasured(row) or unmeasured(theirs):
            counts["unknown"] += 1
            counts["prior_right_unknown"] += not unmeasured(theirs) and pick_right(theirs)
            continue
        mine_pick, their_pick = pick_right(row), pick_right(theirs)
        counts["paired"] += 1
        counts["both_right"] += mine_pick and their_pick
        counts["both_wrong"] += not mine_pick and not their_pick
        counts["built"] += any(row.get("listed_right") or [])
        counts["reference_built"] += any(theirs.get("listed_right") or [])
        counts["pick"] += mine_pick
        counts["reference_pick"] += their_pick
        counts["wins"] += mine_pick and not their_pick
        counts["losses"] += their_pick and not mine_pick
        counts["unwarned_wrong"] += row.get("label") == "wrong"
        counts["reference_unwarned_wrong"] += theirs.get("label") == "wrong"
    # Report disappearance and semantic correctness separately from displayed-value agreement.
    # Older references without typed traces are unmeasured, never treated as equivalent.
    for row in rows:
        stage = row.get("calculation", {}).get("stage")
        if stage:
            key = "calculation_" + stage
            counts[key] = counts.get(key, 0) + 1
        previous = held.get(row["id"])
        if not previous or unmeasured(previous) or not pick_right(previous):
            continue
        old_ids = (previous.get("pool") or {}).get("semantic_ids", [])
        new_ids = (row.get("pool") or {}).get("semantic_ids")
        if not old_ids or new_ids is None:
            continue
        identity = old_ids[previous["pick"]]
        counts["correct_programs_compared"] = counts.get("correct_programs_compared", 0) + 1
        if identity not in new_ids:
            counts["correct_programs_displaced"] = counts.get("correct_programs_displaced", 0) + 1
    return counts


def label_of(kind: str, right: bool) -> str:
    """The per-answer label; an answer most likely wrong (closed.ERRED, retried in serving) is "asked", whether or not
    its first answer is right: the summary counts those right apart (asked_first_right, by pick_right)."""
    if kind == ERRED:
        return "asked"
    return ("flagged_" if kind == WARNED else "") + ("right" if right else "wrong")


def reference(name: str, folder: Path = REFERENCE) -> dict:
    """Each question's reference: its record in the set's last kept measurement."""
    with gzip.open(folder / f"{name}.jsonl.gz", "rt", encoding="utf-8") as source:
        return {row["id"]: row for row in map(json.loads, source) if row}


KEPT_ON = "kept.json"     # beside a reference folder's sets: {set: {"engine_hash", "gate"}}, what each was kept on


def kept_on(name: str, folder: Path = REFERENCE) -> str | None:
    """The engine hash set ``name``'s reference in ``folder`` was kept on (KEPT_ON), or None."""
    path = folder / KEPT_ON
    return (json.loads(path.read_text(encoding="utf-8")).get(name) or {}).get("engine_hash") if path.exists() else None


def keep_reference(name: str, rows: list[dict], folder: Path = REFERENCE, kept: tuple = KEPT, on: tuple = (None, None)) -> None:
    """A kept change's records as the set's reference: the fields KEPT, one line each, no timestamp in the archive; and
    in KEPT_ON, the engine hash it was kept on and the gate record that kept it (``on``). A set of no question is no
    reference."""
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
    held[name] = {"engine_hash": on[0], "gate": None if on[1] is None else Path(on[1]).as_posix()}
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
    and after it, and with the Retry of every likely-wrong answer clicked too (clicked_right: the click's answer where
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
    if theirs is None:
        differs.append("no reference outcome")
    else:
        reference_label = theirs["label"]
        row["reference_label"] = reference_label
        if row.get("miss") is None:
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
            if bool(row.get("error")) != bool(theirs.get("error")):
                differs.append(f"error {row.get('error')} vs {theirs.get('error')}")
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
                not served and row.get("label") not in LABELS):
            what = (row.get("first"), row.get("final")) if served else row.get("label")
            raise SystemExit(f"{target}: {row.get('id')!r} holds {what!r}, which this runner never writes: no record of it is resumed")
    return rows


def tally(counts: dict, row: dict) -> None:
    """A plain replay's record added to its set's counts: questions, misses, errors, mismatches with the reference,
    labels (its own and the reference's), the asked answers whose first answer is right (asked_first_right: shown at
    once before the retry, right by the engine's own pick), each mark's answers and how many are right, the retry's
    outcomes."""
    counts["n"] += 1
    counts["misses"] += row.get("miss") is not None
    counts["errors"] += row.get("error") is not None
    counts["mismatches"] += bool(row.get("differs")) and row.get("miss") is None
    if unmeasured(row):
        return
    counts["labels"][row["label"]] = counts["labels"].get(row["label"], 0) + 1
    if row["label"] == "asked" and row.get("miss") is None and pick_right(row):
        counts["asked_first_right"] = counts.get("asked_first_right", 0) + 1
    if row.get("reference_label") is not None:
        counts["reference_labels"][row["reference_label"]] = counts["reference_labels"].get(row["reference_label"], 0) + 1
    if row.get("level"):     # each of the four marks: how many answers carry it, and how many of those are right
        of = counts["levels"].setdefault(row["level"], {"answers": 0, "right": 0})
        of["answers"] += 1
        of["right"] += pick_right(row)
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
                    first, final = entry.ask(tables, item.question, in_view(item, upload_of(name, args)))
                    row = served_row(item, name, first if isinstance(first, dict) else {}, final if isinstance(final, dict) else {})
                    row["timing"] = {span: round(ms) for span, ms in sorted(entry.timing.items())}
                    if row["level"] == LIKELY_WRONG and row["first"] == "answer":
                        # the owner's table (2026-11-29): the set as served, and with every likely-wrong answer's Retry clicked
                        clicked = entry.click(tables, item.question, final, in_view(item, upload_of(name, args)))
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
    over the dataset's tables as the gate sends them. The convert question's currency is recorded per question.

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

    def select(self, item: DemoItem):
        import tests.test_datasets as gate
        from engine.prepared import request_database
        from engine.relations import request_memo
        from engine.request_state import request_scope
        if item.book not in self.tables:
            self.tables[item.book] = gate._tables(item.folder)
        self.converted = None
        if self.maps is not None:
            record = json.loads((self.maps / f"{item.book}.json").read_text(encoding="utf-8"))
            with scratch_database() as database:
                database.connection.deserialize((self.maps / f"{item.book}.main.sqlite").read_bytes())
                database.connection.deserialize((self.maps / f"{item.book}.kb.sqlite").read_bytes(), name="knowledgebase")
                database.link_with(lambda _tables: maps_links(record, database))
                return self.world.select_query(item.question, normalize_tables(self.tables[item.book]))
        with request_scope(), request_memo(), request_database():
            self.world.begin_request()
            try:
                self.world.link_request(DEMO_AS_OF)
                return self.world.select_query(item.question, normalize_tables(self.tables[item.book]))
            finally:
                self.world.end_request()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sets", default=",".join(SETS))
    parser.add_argument("--limit", type=int)
    parser.add_argument("--ids", type=lambda text: set(text.split(",")), default=set(),
                        help="only these questions, comma-separated ('FD-0278,FD-0279'): a measurement of them, not parity")
    parser.add_argument("--contracts", type=Path, help="development-only JSON mapping IDs to reviewed typed calculations and mutations")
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
    args = parser.parse_args()
    if args.contracts and (args.keep or args.resume or args.served or "demo" in args.sets.split(",")):
        parser.error("calculation audits run in a fresh development replay and cannot update a reference")
    contracts = json.loads(args.contracts.read_text(encoding="utf-8-sig")) if args.contracts else {}
    if args.contracts and (not isinstance(contracts, dict) or not contracts or not all(contracts.values())):
        parser.error("supply at least one complete reviewed contract")
    names = args.sets.split(",")
    if any(name not in SETS for name in names):
        raise SystemExit(f"sets are {SETS}")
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
    for name in names:
        items = chosen(demo_items(args.limit) if name == "demo" else items_of(name, args.limit), args.ids)
        held = reference(name)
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
        variants = variant_runner() if contracts else None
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
                observed = {}
                try:
                    if name == "demo":
                        selection = demo.select(item)
                        row["convert_to"] = demo.converted
                    else:
                        if workbook_key(item, upload_of(name, args)) != book:
                            book, tables = None, None
                            request.close()
                            tables = tables_of(item, upload_of(name, args), args.unstyled)
                            database = request.enter_context(scratch_database())
                            book = workbook_key(item, upload_of(name, args))
                        database.active_sheet = in_view(item, upload_of(name, args))     # each question's own tab in view
                        with observe_pool() as observed:
                            selection = planner.select_query(item.question, tables)
                    row.update(selection_row(item, selection))
                    if query_replay is not None and row["kind"] == ERRED and name != "demo":
                        row["retry"] = retry_row(planner, item, selection)
                except ReplayMiss as miss:
                    book, tables = None, None
                    request.close()
                    row.update(kind=ERRED, label="asked", miss=str(miss), listed_answer=None, choose_p=None, pick=None, listed_right=None)
                except Exception as error:     # the measurement recorded a failed question as asked, with its error
                    book, tables = None, None
                    request.close()
                    row.update(kind=ERRED, label="asked", error=f"{type(error).__name__}: {str(error)[:160]}", listed_answer=[], choose_p=None, pick=None, listed_right=[])
                contract = contracts.get(item.id)
                if contract:
                    audit = calculation_status(observed, contract)
                    audit["answer_right"] = None if unmeasured(row) else pick_right(row)
                    row["calculation"] = audit
                    if audit["stage"] == "selected" and audit["answer_right"] is False:
                        audit["stage"] = "output_or_grading"
                if observed:
                    row["pool"] = pool_evidence(item, observed)
                    if not unmeasured(row):
                        assert row["pool"]["matching_indices"] == [i for i, ok in enumerate(row["listed_right"]) if ok]
                    observed.clear()
                row["calls"] = sorted(replay.used)     # the calls beside the reading call finish in any order
                if contract and not unmeasured(row):
                    try:
                        audit.update(_execution_evidence(selection, row["pick"]))
                        if row["pick"] is not None:
                            _workbook_evidence(audit, tables, selection.answer(row["pick"]), contract)
                        audit["variants"] = variants(planner, item, tables, database.active_sheet, contract)
                    except Exception as exc:
                        audit.update(stage="error", error=type(exc).__name__, detail=str(exc)[:160])
                row["seconds"] = round(time.perf_counter() - clock, 3)
                compare(row, held, name)
                differs = row["differs"]
                tally(counts, row)
                sink.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                sink.flush()
                measured.append(row)
                if row["miss"] is not None:
                    print(f"MISS {name} {item.id}: {row['miss']} (body in {out / 'misses'})", flush=True)
                elif differs:
                    print(f"MISMATCH {name} {item.id}: {'; '.join(differs)}", flush=True)
                if (at + 1) % 25 == 0:
                    print(f"{name} {at + 1}/{len(items)} {round(time.time() - started)}s misses {counts['misses']} mismatches {counts['mismatches']}", flush=True)
        counts["seconds"] = round(time.time() - started, 1)
        read = whole(measured, items)
        counts.update(whole=read["whole"], missing=read["missing"], repeated=read["repeated"], outside=read["outside"])
        counts["gate"] = gate(measured, held)
        counts["calibration"] = calibration(measured)
        if contracts:
            audits = [row["calculation"] for row in measured if "calculation" in row]
            counts["audited"] = len(audits)
            cases = [c for a in audits for c in (a, *a.get("variants", ()))]
            counts["audit_cases"] = len(cases)
            counts["audit_selected_right"] = sum(c.get("stage") == "selected" and bool(c.get("answer_right"))
                                                   for c in cases)
            counts["workbook_unmeasured"] = sum(c.get("workbook") == "unmeasured" for c in cases)
            counts["audit_failures"] = sum(
                c.get("stage") != "selected" or not c.get("answer_right") or c.get("emitters") != "agree"
                or c.get("served_parity") != "agree" or not c.get("explanation_consistent") or c.get("workbook") != "agree"
                for a in audits for c in (a, *a.get("variants", ())))
        if query_replay is not None:
            counts["retry_tokens_sent"] = list(query_replay.tokens)
        totals[name] = counts
        print(json.dumps({"set": name, **counts}), flush=True)
        if args.keep and (counts["misses"] or counts["errors"] or not counts["whole"]):     # the sets after it are still measured; this one is run again
            print(f"NOT kept {name}'s reference: a reference is a whole set measured in one run with no miss and no error "
                  f"({counts['n']} questions, {counts['misses']} misses, {counts['errors']} errors here)", flush=True)
            refused.append(name)
        elif args.keep:
            keeps.append((name, measured, REFERENCE, KEPT, args.kept_on))
    if args.keep:
        keep_generation(keeps, refused)
    (out / f"summary_{'_'.join(names)}.json").write_bytes((json.dumps(totals, indent=1) + "\n").encode("utf-8"))
    if vectors is not None:
        print(f"vectors read live: {vectors.read_live}", flush=True)
    clean = all(counts["misses"] == 0 and counts["mismatches"] == 0 and counts["errors"] == 0 and counts["whole"] for counts in totals.values())
    print("parity" if clean else "NOT at parity", flush=True)
    if contracts:
        clean = clean and sum(c.get("audited", 0) for c in totals.values()) == len(contracts)
        clean = clean and not any(c.get("audit_failures", 0) for c in totals.values())
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
