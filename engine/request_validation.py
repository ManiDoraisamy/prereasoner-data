"""Canonical validation for requests that carry user tables.

The engine and orchestrator accept different top-level request shapes, but table
names and payload limits must mean exactly the same thing at both boundaries.
This module is intentionally lightweight so the chat image can import it without
loading the SQL/model runtime.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from engine.analysis import AnalysisError, validate_analysis_spec

def _upload_limits() -> dict:
    """The upload limits' one definition (web/public/lib/upload-limits.js, the JSON between its two marks), which the page,
    the Excel task pane and the Sheets add-on read too: raising a limit is one change there. The engine's and the chat's
    images carry the file beside engine/ (Dockerfile, Dockerfile.orchestrator)."""
    text = (Path(__file__).resolve().parents[1] / "web" / "public" / "lib" / "upload-limits.js").read_text(encoding="utf-8")
    return json.loads(text.split("/*LIMITS*/", 1)[1].split("/*END LIMITS*/", 1)[0])


UPLOAD_LIMITS = _upload_limits()
MAX_QUESTION_CHARS = UPLOAD_LIMITS["questionChars"]
MAX_HISTORY_ITEMS = UPLOAD_LIMITS["historyItems"]
MAX_HISTORY_CHARS = UPLOAD_LIMITS["historyChars"]
MAX_TABLES = UPLOAD_LIMITS["sheets"]
# Each of a table's columns is a column of every copy the request database holds of it (engine/prepared.py's load, the
# searched copy with its key, compose's views with the columns they join), and SQLite holds at most 2,000: half that
# leaves a copy its room (tests/test_request_limits.py pins it). A wide workbook's first question has to land inside
# the chat's wait for the engine (engine/request_deadline.py REPLY_SECONDS, 250 s): the hospital workbook's tab of 354
# columns ran past it on an instance of 4 vCPU twice (180 s, release efc24592, 2026-12-02; 242 s, release 43ffd4b3,
# 2026-12-05, 106 of them waiting on the tab's preparation). An instance is 8 vCPU in Cloud Run's second generation
# since 2026-12-12, which prepares a workbook in 0.7 of the time (DECISIONS.md).
MAX_UPLOAD_COLUMNS = UPLOAD_LIMITS["columns"]
# A workbook's cells and a request's characters are its limits: a tab may hold as many rows, and a table as many
# characters, as they allow (the owner's decision, 2026-12-16; DECISIONS.md "The cell limit governs a tab's rows").
# Counted on the sheets' CSV as read, before any row is built (upload_shape_error).
MAX_UPLOAD_CELLS = UPLOAD_LIMITS["cells"]
MAX_TABLE_DISPLAY_NAME_CHARS = UPLOAD_LIMITS["nameChars"]
# One request's body as it travels, the engine's and the chat's alike (Cloud Run takes 32 MiB). A body that escaping or
# a wide script takes past it is refused whole (request_limits, 413); every client measures the body it sends against
# the same number first. A sheets upload (POST /api/conversation/sync) alone may travel gzip-compressed, read through a
# bounded decompression whose expanded bytes stop at MAX_SYNC_BYTES (request_limits.read_json_object). A request's
# tables are at most its expanded body, each character at least one byte, so their characters are bounded by it and by
# nothing smaller (20,000,000 until 2026-12-17 refused DataBench's TripAdvisor, 22,984,378 characters, in a body of
# about 23.5 MB).
MAX_REQUEST_BYTES = UPLOAD_LIMITS["requestBytes"]
MAX_SYNC_BYTES = UPLOAD_LIMITS["syncBytes"]
MAX_TABLE_TOTAL_CHARS = UPLOAD_LIMITS["totalChars"]
# The title lines an import record carries from over a sheet's header (web/public/lib/workbook-import.js): the nearest
# lines, the cells a line holds, the characters a cell keeps.
MAX_IMPORT_TITLE_LINES = UPLOAD_LIMITS["titles"]["lines"]
MAX_IMPORT_LINE = 1_048_576     # a sheet holds no line past this one
MAX_IMPORT_TITLE_CELLS = UPLOAD_LIMITS["titles"]["cells"]
MAX_IMPORT_TITLE_CHARS = UPLOAD_LIMITS["titles"]["chars"]
MAX_IMPORT_BESIDE_CHARS = UPLOAD_LIMITS["besideChars"]     # what a number format shows on either side of a number
_SOURCE_HASH_RE = re.compile(r"[0-9a-f]{64}")

# PostgreSQL identifiers are limited to 63 bytes. Runtime bridge tables append
# " unconnected to knowledgebase" (29 characters), so uploaded identifiers use
# at most 34 ASCII bytes and can never be silently truncated into a collision.
MAX_TABLE_IDENTIFIER_BYTES = 34
_KNOWN_TABLE_EXTENSIONS = re.compile(r"\.(csv|tsv|txt|xlsx|xlsm|xls)$", re.IGNORECASE)
REQUEST_ID_MOST = 128
_SAFE_REQUEST_ID = re.compile(rf"^[A-Za-z0-9_-]{{1,{REQUEST_ID_MOST}}}$")
_CONVERSATION_ID = re.compile(r"^c_[0-9a-f]{32}$")


def validate_source(source):
    """Bounded, descriptive import provenance; never execution instructions."""
    if not isinstance(source, dict):
        raise RequestValidationError("table source must be an object")
    kind = source.get("kind")
    if not isinstance(kind, str) or kind not in {"example", "google-sheets", "google-sheets-addon", "excel", "csv", "upload"}:
        raise RequestValidationError("table source kind is invalid")
    normalized = {"kind": kind}
    warnings = source.get("warnings")
    if warnings is not None:
        if not isinstance(warnings, list) or len(warnings) > 32 or any(
            not isinstance(item, str) or len(item) > 4096 for item in warnings
        ):
            raise RequestValidationError("table source warnings are invalid")
        normalized["warnings"] = list(warnings)
    scope = source.get("scope")
    if scope is not None:
        if not isinstance(scope, dict) or not isinstance(scope.get("mode"), str) or scope.get("mode") not in {"active", "all"}:
            raise RequestValidationError("table source scope is invalid")
        normalized["scope"] = {"mode": scope["mode"]}
        for key in ("included", "available"):
            names = scope.get(key)
            if not isinstance(names, list) or len(names) > 256 or any(
                not isinstance(name, str) or len(name) > 128 for name in names
            ):
                raise RequestValidationError("table source scope names are invalid")
            normalized["scope"][key] = list(names)
    return normalized


def validate_import_metadata(value, *, row_count=None, column_names=None):
    """Bounded descriptive source positions, never data-normalization instructions.

    Legacy display-only import records have no row map and retain their old
    behavior. Physical addresses require a complete original-sheet row/column map.
    A sheet the person added a row or a column to in the app has no such map, and
    keeps the title lines, the cell indents and the texts beside its numbers it is
    read by (web/public/lib/workbook.js editedSheet); its column map names the
    columns the file had, the first ones.
    Optional observed shape is supplied after the canonical CSV parser runs.
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise RequestValidationError("table import metadata must be an object")
    placed = "sourceRows" in value
    if not placed and not value.keys() & {"titles", "indentLevels", "besideNumbers"}:
        return None
    mapping = value["sourceRows"] if placed else {"encoding": "ranges", "count": 0, "ranges": []}
    if (not isinstance(mapping, dict) or set(mapping) != {"encoding", "count", "ranges"}
            or mapping["encoding"] != "ranges" or type(mapping["count"]) is not int
            or not 0 <= mapping["count"] <= MAX_UPLOAD_CELLS
            or not isinstance(mapping["ranges"], list) or len(mapping["ranges"]) > MAX_UPLOAD_CELLS):
        raise RequestValidationError("table import row map is invalid")
    if placed and row_count is not None and mapping["count"] != row_count:
        raise RequestValidationError("table import row map does not match its CSV rows")
    offset, last_source = 0, 0
    for run in mapping["ranges"]:
        if (not isinstance(run, list) or len(run) != 3 or any(type(i) is not int for i in run)
                or run[0] != offset or run[1] <= last_source or run[2] <= 0
                or run[1] + run[2] - 1 > 1048576):
            raise RequestValidationError("table import row ranges are invalid")
        offset += run[2]
        last_source = run[1] + run[2] - 1
    if offset != mapping["count"]:
        raise RequestValidationError("table import row ranges do not cover its declared rows")
    def col_number(text):
        out = 0
        for letter in text:
            out = out * 26 + ord(letter) - ord("A") + 1
        return out

    bindings = value.get("columnBindings")
    if (not isinstance(bindings, list) or not 1 <= len(bindings) <= MAX_UPLOAD_COLUMNS
            or any(not isinstance(b, dict) or not isinstance(b.get("name"), str)
                   or not 1 <= len(b["name"]) <= 256 or not isinstance(b.get("column"), str)
                   or not re.fullmatch(r"[A-Z]{1,3}", b["column"])
                   or col_number(b["column"]) > 16384 for b in bindings)
            or len({b["column"] for b in bindings}) != len(bindings)):
        raise RequestValidationError("table import column map is invalid")
    if column_names is not None and [b["name"] for b in bindings] != list(column_names)[:None if placed else len(bindings)]:
        raise RequestValidationError("table import column map does not match its CSV columns")
    sheet = value.get("sourceSheet")
    if not isinstance(sheet, str) or not 1 <= len(sheet) <= MAX_TABLE_DISPLAY_NAME_CHARS:
        raise RequestValidationError("table import source sheet is invalid")
    source_range = value.get("sourceRange")
    if source_range is not None:
        match = re.fullmatch(r"([A-Z]{1,3})([1-9]\d{0,6})(?::([A-Z]{1,3})([1-9]\d{0,6}))?", source_range) if isinstance(source_range, str) else None
        if match is None:
            raise RequestValidationError("table import source range is invalid")

        left, top = col_number(match[1]), int(match[2])
        right, bottom = col_number(match[3] or match[1]), int(match[4] or match[2])
        if (not 1 <= left <= right <= 16384 or not 1 <= top <= bottom <= 1048576
                or any(not left <= col_number(b["column"]) <= right for b in bindings)
                or any(run[1] < top or run[1] + run[2] - 1 > bottom for run in mapping["ranges"])):
            raise RequestValidationError("table import cell lies outside its source range")
    out = {"sourceSheet": sheet, "sourceRange": source_range,
           "columnBindings": [{"name": b["name"], "column": b["column"]} for b in bindings]}
    if placed:
        out["sourceRows"] = {"encoding": "ranges", "count": mapping["count"],
                             "ranges": [list(run) for run in mapping["ranges"]]}
    # Preserve only the bounded header fact used by the existing upload preview.
    if "headerRow" in value:
        header = value["headerRow"]
        if header is not None and (type(header) is not int or not 1 <= header <= 1048576):
            raise RequestValidationError("table import header row is invalid")
        out["headerRow"] = header
    if "titles" in value:
        out["titles"] = _import_titles(value["titles"], {b["column"] for b in bindings})
    if "indentLevels" in value:
        out["indentLevels"] = _import_indent_levels(value["indentLevels"])
    if "besideNumbers" in value:
        out["besideNumbers"] = _import_beside(value["besideNumbers"], {b["column"] for b in bindings})
    return out


def _import_beside(entries, columns):
    """What the number formats of a sheet show beside its numbers, which the CSV's digits leave out, as an import record
    carries it (engine/tables.py table_grid gives it to the sheet compiler): [[column letter, the text before the number,
    the text after it, [[line, lines], ...]], ...], each column one of the record's own, one of the two texts or both,
    within MAX_IMPORT_BESIDE_CHARS each, its runs of lines in order, counted as the indent levels' are."""
    if not isinstance(entries, list) or not entries:
        raise RequestValidationError("table import number texts are invalid")
    for entry in entries:
        if (not isinstance(entry, list) or len(entry) != 4 or not isinstance(entry[0], str) or entry[0] not in columns
                or any(not isinstance(text, str) or len(text) > MAX_IMPORT_BESIDE_CHARS for text in entry[1:3]) or not (entry[1] or entry[2])
                or not isinstance(entry[3], list) or not entry[3]):
            raise RequestValidationError("table import number texts are invalid")
        end = 0
        for run in entry[3]:
            if (not isinstance(run, list) or len(run) != 2 or any(type(i) is not int for i in run)
                    or run[0] < end or not 1 <= run[1] <= MAX_IMPORT_LINE - run[0]):
                raise RequestValidationError("table import number texts are invalid")
            end = run[0] + run[1]
    return [[column, before, after, [[line, lines] for line, lines in runs]] for column, before, after, runs in entries]


def _import_indent_levels(levels):
    """The cell indent of a sheet's lines an import record carries (engine/tables.py table_grid gives it to the sheet
    compiler): runs [[line, level, lines], ...] in order, none over another; a line is counted from 0 at the first
    line under the CSV's header line, its blank lines counted, and the level is the host's cell indent of each
    line's first filled cell (Excel's, 1 to 250)."""
    if not isinstance(levels, list) or not 1 <= len(levels) <= MAX_IMPORT_LINE:
        raise RequestValidationError("table import indent levels are invalid")
    end = 0
    for entry in levels:
        if (not isinstance(entry, list) or len(entry) != 3 or any(type(i) is not int for i in entry)
                or entry[0] < end or not 1 <= entry[1] <= 250 or not 1 <= entry[2] <= MAX_IMPORT_LINE - entry[0]):
            raise RequestValidationError("table import indent levels are invalid")
        end = entry[0] + entry[2]
    return [[entry[0], entry[1], entry[2]] for entry in levels]


def _import_titles(titles, columns):
    """The title lines over a sheet's header an import record carries (engine/tables.py table_grid sets them over the
    header): [[how many lines over the header line, [[column letter, text], ...]], ...], nearest first, each column
    one of the record's own, every text a cell's, within MAX_IMPORT_TITLE_LINES, _CELLS and _CHARS."""
    if not isinstance(titles, list) or not 1 <= len(titles) <= MAX_IMPORT_TITLE_LINES:
        raise RequestValidationError("table import titles are invalid")
    out, last = [], 0
    for line in titles:
        if not isinstance(line, list) or len(line) != 2 or type(line[0]) is not int or not last < line[0] <= 64:
            raise RequestValidationError("table import titles are invalid")
        cells = line[1]
        if (not isinstance(cells, list) or not 1 <= len(cells) <= MAX_IMPORT_TITLE_CELLS
                or any(not isinstance(cell, list) or len(cell) != 2 or not isinstance(cell[0], str) or cell[0] not in columns
                       or not isinstance(cell[1], str) or not 1 <= len(cell[1]) <= MAX_IMPORT_TITLE_CHARS for cell in cells)
                or len({cell[0] for cell in cells}) != len(cells)):
            raise RequestValidationError("table import titles are invalid")
        out.append([line[0], [[cell[0], cell[1]] for cell in cells]])
        last = line[0]
    return out
_EXECUTION_USE = {
    "auto": "auto",
    "sql": "sql",
    "py": "python",
    "python": "python",
    "both": "verify",
    "verify": "verify",
}


@dataclass(eq=False)            # not frozen: a generator's ``with`` sets the traceback of what passes through it
class RequestValidationError(ValueError):
    message: str
    status_code: int = 400
    code: str = ""              # what a caller acts on, where it has something to do (engine/changed_rows.py)

    def __str__(self) -> str:
        return self.message


def _table_stem(name: object) -> str:
    """What an identifier keeps of a display name: "" where it holds no Latin letter, digit or underscore."""
    stem = _KNOWN_TABLE_EXTENSIONS.sub("", str(name or "").strip())
    return re.sub(r"[^0-9A-Za-z_]+", "_", stem).strip("_").lower()


def canonical_table_name(name: object, index: int = 0) -> str:
    """Return one collision-resistant SQL/planner identifier for a display name."""
    normalized = _table_stem(name) or f"t{index}"
    if len(normalized.encode("ascii")) <= MAX_TABLE_IDENTIFIER_BYTES:
        return normalized
    digest = hashlib.sha256(normalized.encode("ascii")).hexdigest()[:8]
    prefix = normalized[:MAX_TABLE_IDENTIFIER_BYTES - len(digest) - 1].rstrip("_")
    return f"{prefix}_{digest}"


def canonical_table_names(names) -> list[str]:
    """An identifier apiece for a request's tables, in their order. Tabs whose names differ only in what an identifier
    does not keep share one ("2024 売上" and "2024 顧客", "Sales (US)" and "Sales - US"): the first by name takes it and
    each after it the next number no other tab has ("2024", "2024_2"). Such a workbook was refused until 2026-12-24.
    The names alone decide, never their order: the Sheets sidebar sends the tab in view first, and a tab renamed by
    where the person stood would be another table to every earlier answer."""
    by_name = sorted(range(len(names)), key=lambda at: (str(names[at] or "").strip(), at))
    unnamed = [at for at in by_name if not _table_stem(names[at])]
    own = [canonical_table_name(name, unnamed.index(at) if at in unnamed else 0) for at, name in enumerate(names)]
    given: dict[int, str] = {}
    for at in by_name:
        identifier, number = own[at], 1
        while identifier in given.values() or (number > 1 and identifier in own):
            number += 1
            suffix = f"_{number}"
            identifier = own[at][:MAX_TABLE_IDENTIFIER_BYTES - len(suffix)].rstrip("_") + suffix
        given[at] = identifier
    return [given[at] for at in range(len(names))]


def display_names(tables) -> list[str]:
    """The name a person gave each of a request's or a stored snapshot's tables, in their order: what every answer calls
    it ("Sales (US)", where its identifier is "sales_us"). A table says it (``display_name``) where its record does not
    already: a tab of a workbook is named by its import record (``sourceSheet``) when that name gives the table its
    identifier, as it does in every chat a sidebar or a task pane began, or by that name and "summaries" (the table the
    importer sets a tab's total rows aside in: web/public/lib/workbook-import.js), and any other table by its identifier.
    A file of one sheet is named by the file, which its sheet's name ("Sheet1") does not give."""
    tabs = [((table.get("import") or {}).get("sourceSheet") or "").strip() or table["name"] for table in tables]
    tabs = [totals if canonical_table_name(totals := f"{tab} summaries") == table["name"] else tab
            for table, tab in zip(tables, tabs)]
    return [table.get("display_name") or (tab if identifier == table["name"] else table["name"])
            for table, tab, identifier in zip(tables, tabs, canonical_table_names(tabs))]


def _optional_id(req: dict, name: str, *, conversation: bool = False) -> str | None:
    value = req.get(name)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise RequestValidationError(f"{name} is invalid")
    value = value.strip()
    pattern = _CONVERSATION_ID if conversation else _SAFE_REQUEST_ID
    if not pattern.fullmatch(value):
        raise RequestValidationError(f"{name} is invalid")
    return value


def validate_id(req: dict) -> str:
    """The ``id`` a request names, "" where it names none. Text that is no conversation of the caller's is the store's to
    refuse (NotOwned, 404). A number, true, a list or an object raised TypeError in the store's check of the id's form:
    a request to save a chat and one to delete a chat answered 500 (2026-12-26)."""
    value = req.get("id")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise RequestValidationError("id must be text")
    return value


def stored_json(value, what: str) -> tuple[str, int]:
    """``value`` as the compact JSON text a jsonb column keeps, and its size in bytes. PostgreSQL keeps no NaN or infinity,
    no NUL and no half of a surrogate pair: ``what`` holds one is the request's error, not the store's."""
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        size = len(encoded.encode("utf-8"))
        # the escape of a NUL, not text that spells one
        kept = "\\u0000" not in encoded or "\\u0000" not in encoded.replace("\\\\", "")
    except ValueError:
        kept = False
    if not kept:
        raise RequestValidationError(f"{what} holds a character or a number that cannot be stored")
    return encoded, size


def validate_tables(value, *, allow_single: bool = False) -> list[dict]:
    """Validate table objects and give each its identifier (canonical_table_names) as ``name`` beside the name the
    person gave it (``display_name``): the engine reads tables by the first and an answer calls them by the second. A
    table that comes with a ``display_name``, as this returned it, is named by that: the chat service validates an API
    chat's tables and sends them on to the engine, which validates them again."""
    if allow_single and isinstance(value, dict):
        value = [value]
    if value is None:
        return []
    if not isinstance(value, list):
        raise RequestValidationError("tables must be a list")
    if len(value) > MAX_TABLES:
        raise RequestValidationError(f"tables must contain at most {MAX_TABLES} items", 413)

    tables, names = [], []
    total_chars = 0
    for index, table in enumerate(value):
        if not isinstance(table, dict):
            raise RequestValidationError("each table must be an object")
        raw_name = table.get("display_name")
        if raw_name in (None, ""):
            raw_name = table.get("name")
        data = table.get("data", "")
        if raw_name in (None, ""):
            raw_name = f"t{index}"
        if data is None:
            data = ""
        if not isinstance(raw_name, str) or not isinstance(data, str):
            raise RequestValidationError("table name and data must be strings")
        display_name = raw_name.strip()
        if len(display_name) > MAX_TABLE_DISPLAY_NAME_CHARS:
            raise RequestValidationError("table name is too long")
        total_chars += len(data)
        if total_chars > MAX_TABLE_TOTAL_CHARS:
            raise RequestValidationError("uploaded tables are too large", 413)
        names.append(display_name)
        normalized = {"name": display_name, "display_name": display_name, "data": data}
        source = table.get("source")
        if source is not None:
            normalized["source"] = validate_source(source)
        imported = validate_import_metadata(table.get("import"))
        if imported is not None:
            normalized["import"] = imported
        tables.append(normalized)
    for table, identifier in zip(tables, canonical_table_names(names)):
        table["name"] = identifier
    return tables


def table_in_view(tables, tab: str | None) -> str | None:
    """The table of the tab a client has in view (validate_active_sheet), among a request's tables: the first whose
    import record names that tab (its ``sourceSheet``); of tables sent with no record, the one its person calls by
    that name (``display_name``), then the one the name gives an identifier (canonical_table_name: a tab "Sales" of a
    file "sales.csv"); else None. An identifier is given among the request's tabs, so by it alone "Sales - US" was the
    tab "Sales (US)" beside it (2026-12-25), and a tab named in no Latin letter was always "t0" (2026-12-24). The
    spaces at the ends of a tab's name do not count: the request's word is read without them, and its record keeps
    them."""
    tab = (tab or "").strip()
    if not tab:
        return None
    own = [(table["import"]["sourceSheet"] if table.get("import") else table.get("display_name") or table["name"]).strip()
           for table in tables]
    if tab in own:
        return tables[own.index(tab)]["name"]
    identifier = canonical_table_name(tab) if _table_stem(tab) else None
    return next((table["name"] for table in tables if not table.get("import") and table["name"] == identifier), None)


def validate_files(value) -> list[dict]:
    """The files of an API key's request in its order, each as validate_tables gives a table ({name, display_name,
    data}), one of changed rows with its "key" (engine/changed_rows.py). Several files may be of one table, the one
    their name says, so the tables they are of are what is checked as an upload's tables are."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise RequestValidationError("tables must be a list")
    files: list[tuple[str, str, str | None]] = []
    of_table: dict[str, list[str]] = {}
    for index, file in enumerate(value):
        if not isinstance(file, dict):
            raise RequestValidationError("each table must be an object")
        name, data, key = file.get("display_name") or file.get("name") or f"t{index}", file.get("data") or "", file.get("key")
        if not isinstance(name, str) or not isinstance(data, str):
            raise RequestValidationError("table name and data must be strings")
        if not isinstance(key, (str, type(None))):
            raise RequestValidationError("a changed-rows file's key must be a column's header")
        files.append((name.strip(), data, key))
        of_table.setdefault(name.strip(), []).append(data)
    checked = validate_tables([{"name": name, "data": "".join(texts)} for name, texts in of_table.items()])
    tables = dict(zip(of_table, checked))
    return [{**tables[name], "data": data, **({"key": key} if key is not None else {})} for name, data, key in files]


def upload_shape_error(shapes) -> str | None:
    """A client-facing error when an upload exceeds its bounds, on each table's (name, columns, data rows): a table's
    columns, the workbook's cells. A tab's rows have no bound of their own: the cells bound them (2026-12-16). An
    uploaded sheet's shape is counted on its CSV as read, as the table loader counts it (engine/tables.py csv_shape:
    quoted newlines and blank rows alike), so a sheet past the bounds is refused before any of its rows is built
    (engine/server.py _sheet_readings; until 2026-12-20 the built tables were counted, upload_limit_error). The HTTP
    handlers refuse an oversized upload with it; they never silently discard user data."""
    total_cells = 0
    for name, width, rows in shapes:
        if width > MAX_UPLOAD_COLUMNS:
            return f"{name} has too many columns; maximum is {MAX_UPLOAD_COLUMNS}"
        total_cells += rows * width
    if total_cells > MAX_UPLOAD_CELLS:
        return f"The uploaded workbook has too many cells; maximum is {MAX_UPLOAD_CELLS}"
    return None


def validate_question(value, *, field: str = "question") -> str:
    if not isinstance(value, str) or not value.strip():
        raise RequestValidationError(f"{field} is required")
    value = value.strip()
    if len(value) > MAX_QUESTION_CHARS:
        raise RequestValidationError(f"{field} is too long", 413)
    return value


def validate_as_of(value) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise RequestValidationError("as_of must be an ISO date")
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError as exc:
        raise RequestValidationError("as_of must be an ISO date") from exc


def validate_execution_use(value) -> str | None:
    """Normalize the user-facing deterministic backend selector.

    ``use`` is deliberately request-local.  The deployment environment still supplies the
    default mode, while a signed-in browser may explicitly request SQL, Python, or parity
    verification for one named analysis without mutating process-wide configuration.
    """
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise RequestValidationError("use must be sql, py, or both")
    normalized = value.strip().lower()
    try:
        return _EXECUTION_USE[normalized]
    except KeyError as exc:
        raise RequestValidationError("use must be sql, py, or both") from exc


def validate_source_hash(req: dict) -> str | None:
    """The stored source snapshot a request names instead of carrying its tables (64 hex), with the
    conversation that stores it."""
    value = req.get("source_hash")
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not _SOURCE_HASH_RE.fullmatch(value):
        raise RequestValidationError("source_hash is invalid")
    if not req.get("conversation_id"):
        raise RequestValidationError("source_hash needs the conversation_id that stores it")
    return value


def validate_base_hash(req: dict) -> str | None:
    """The stored snapshot a sync's sheets were edited from (64 hex), with the id of the conversation that stores it
    (engine/conversations.py sync_conversation_source ``base``)."""
    value = req.get("base_hash")
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not _SOURCE_HASH_RE.fullmatch(value):
        raise RequestValidationError("base_hash is invalid")
    if not req.get("id"):
        raise RequestValidationError("base_hash needs the id of the conversation that stores it")
    return value


def validate_active_sheet(req: dict) -> str | None:
    """The name of the tab the person has open, from a client that has tabs: the own-data path's records name its table
    (table_in_view; engine/prepared.py RequestDatabase.active_sheet)."""
    value = req.get("active_sheet")
    if value in (None, ""):
        return None
    if not isinstance(value, str) or len(value.strip()) > MAX_TABLE_DISPLAY_NAME_CHARS:
        raise RequestValidationError("active_sheet is invalid")
    return value.strip() or None


def validate_reason_request(req: object) -> dict:
    """Validate the authenticated /api/reason and /api/knowledge body."""
    if not isinstance(req, dict):
        raise RequestValidationError("request must be a JSON object")
    # The conversation keeps the question and its sheets. The sheets are checked as the store encodes them
    # (engine/conversations.py resolve_conversation): encoded here as well, 34,500 rows added 37 ms to a question.
    stored_json({key: value for key, value in req.items() if key not in ("tables", "data")}, "the question")
    normalized = dict(req)
    normalized["question"] = validate_question(req.get("question"))
    normalized["tables"] = validate_tables(req.get("tables"), allow_single=True)
    normalized["source_hash"] = validate_source_hash(req)
    normalized["active_sheet"] = validate_active_sheet(req)
    if normalized["tables"] and normalized["source_hash"]:
        raise RequestValidationError("send tables or a source_hash, not both")
    if not normalized["tables"] and not normalized["source_hash"]:
        data = req.get("data", "")
        if not isinstance(data, str):
            raise RequestValidationError("CSV data must be text")
        if len(data) > MAX_TABLE_TOTAL_CHARS:
            raise RequestValidationError("uploaded table is too large", 413)
        raw_name = req.get("table", "data")
        if not isinstance(raw_name, str):
            raise RequestValidationError("table name must be text")
        if len(raw_name.strip()) > MAX_TABLE_DISPLAY_NAME_CHARS:
            raise RequestValidationError("table name is too long")
        normalized["data"] = data
        normalized["table"], normalized["display_name"] = canonical_table_name(raw_name, 0), raw_name.strip()
    normalized["jobId"] = _optional_id(req, "jobId")
    normalized["conversation_id"] = _optional_id(req, "conversation_id", conversation=True)
    normalized["as_of"] = validate_as_of(req.get("as_of"))
    normalized["use"] = validate_execution_use(req.get("use"))
    if not isinstance(req.get("retry", False), bool):
        raise RequestValidationError("retry must be true or false")
    normalized["retry"] = req.get("retry", False)
    if not isinstance(req.get("prefetch", False), bool):
        raise RequestValidationError("prefetch must be true or false")
    normalized["prefetch"] = req.get("prefetch", False)
    if normalized["prefetch"] and (normalized["retry"] or not normalized["conversation_id"] or req.get("analysis")
                                   or req.get("decomposition") or req.get("dataset_ops") or normalized["jobId"]):
        # A prefetch reads a question ahead of the request that asks it, on a conversation that exists: it records
        # nothing, so it carries nothing to record.
        raise RequestValidationError("a prefetch names its conversation and carries no analysis, decomposition, "
                                     "dataset ops, job or retry")
    if not isinstance(req.get("describe", False), bool):
        raise RequestValidationError("describe must be true or false")
    normalized["describe"] = req.get("describe", False)
    if normalized["describe"] and (normalized["prefetch"] or normalized["retry"] or req.get("analysis")
                                   or req.get("decomposition") or req.get("dataset_ops")):
        # What the sheets hold (engine/tables.py sheets_held) is no answer: it opens no analysis and has no retry.
        raise RequestValidationError("a describe carries no analysis, decomposition, dataset ops, prefetch or retry")
    normalized["dataset_ops"] = _validate_dataset_ops_shape(req.get("dataset_ops"))
    try:
        from engine.decomposition import DecompositionError, validate_decomposition

        normalized["decomposition"] = validate_decomposition(req.get("decomposition"))
    except DecompositionError as exc:
        raise RequestValidationError(str(exc)) from exc
    try:
        normalized["analysis"] = validate_analysis_spec(req.get("analysis"))
    except AnalysisError as exc:
        raise RequestValidationError(str(exc)) from exc
    return normalized


def _validate_dataset_ops_shape(ops):
    """Structural bounds for the dataset-semantics op list (transport tier only).

    Grammar and table binding are owned by engine.dataset_semantics.validate_ops — that tier reads
    the parsed tables, which this module deliberately does not. Here we only refuse shapes that
    could not possibly be ops (non-lists, non-string fields, oversized payloads) before anything
    reaches a conversation write."""
    if ops is None:
        return None
    if not isinstance(ops, list):
        raise RequestValidationError("dataset_ops must be a list")
    if len(ops) > 50:
        raise RequestValidationError("too many dataset_ops")
    import json as _json
    for op in ops:
        if not isinstance(op, dict):
            raise RequestValidationError("each dataset op must be an object")
        for key in ("op", "table", "column"):
            value = op.get(key)
            if not isinstance(value, str) or not value or len(value) > 200:
                raise RequestValidationError(f"dataset op field {key!r} must be a short string")
        metadata = op.get("metadata")
        if metadata is not None and not isinstance(metadata, dict):
            raise RequestValidationError("dataset op metadata must be an object")
        if len(_json.dumps(op, ensure_ascii=False)) > 2000:
            raise RequestValidationError("dataset op is too large")
    return ops


# A chat turn's key (engine/conversations.py TurnStore): its client makes it once for the question, and keeps it for
# the request it sends again after a 409 and for the turn's retry; the server keeps the turn under it.
TURN_KEY = re.compile(r"[A-Za-z0-9_-]{8,64}")
TURN_STATUSES = ("answered", "clarified", "failed", "chat")
MAX_TURN_REPLY_CHARS = 100_000
MAX_TURN_OBJECT_BYTES = 64 * 1024        # a turn's mark, as encoded
MAX_TURN_CALLS = 20
_TURN_ANALYSIS_FIELDS = ("analysis_id", "slug", "revision", "dataset_version", "action", "stale")
TURN_CALL_FIELDS = ("jobId", "question", "read_as")


def validate_turn_key(value, *, field: str = "turnKey") -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not TURN_KEY.fullmatch(value):
        raise RequestValidationError(f"{field} is invalid")
    return value


def _turn_reply(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise RequestValidationError("turn reply must be text")
    if len(value) > MAX_TURN_REPLY_CHARS:
        raise RequestValidationError("turn reply is too long", 413)
    return value


def _turn_analysis(value) -> dict | None:
    """The analysis a turn answered with, as its descriptor names it (engine/server.py), or None."""
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("analysis_id"), str):
        raise RequestValidationError("turn analysis is invalid")
    descriptor = {key: value[key] for key in _TURN_ANALYSIS_FIELDS if key in value}
    revision = descriptor.get("revision")
    if type(revision) is not int or not 1 <= revision <= 1_000_000:
        raise RequestValidationError("turn analysis is invalid")
    if any(not isinstance(descriptor.get(key, ""), str) for key in ("slug", "action")):
        raise RequestValidationError("turn analysis is invalid")
    return descriptor


def _turn_version(value) -> int | None:
    """The version of the conversation's sheets a turn's answer read (engine/server.py ``dataset_version``), or None
    for a turn that read none."""
    if value is None:
        return None
    if type(value) is not int or not 1 <= value <= 2_147_483_647:
        raise RequestValidationError("turn dataset version is invalid")
    return value


def _turn_mark(value) -> dict | None:
    """The answer's mark (engine/tables.py answer_check), kept as the engine wrote it, bounded."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise RequestValidationError("turn check is invalid")
    if stored_json(value, "a turn's check")[1] > MAX_TURN_OBJECT_BYTES:
        raise RequestValidationError("turn check is too large", 413)
    return value


def _turn_calls(value) -> list[dict]:
    """A turn's engine calls, each by its TURN_CALL_FIELDS: what a client's read-as line is drawn from. A line longer
    than a question is cut to one: the record of an answer the person holds is not refused for the length of its line."""
    calls = value or []
    if not isinstance(calls, list) or len(calls) > MAX_TURN_CALLS:
        raise RequestValidationError("turn calls are invalid")
    kept = []
    for call in calls:
        if not isinstance(call, dict):
            raise RequestValidationError("turn calls are invalid")
        fields = {name: call[name] for name in TURN_CALL_FIELDS if call.get(name) is not None}
        if any(not isinstance(text, str) for text in fields.values()):
            raise RequestValidationError("turn calls are invalid")
        kept.append({name: text if len(text) <= MAX_QUESTION_CHARS else text[:MAX_QUESTION_CHARS - 1] + "…"
                     for name, text in fields.items()})
    return kept


def validate_turn_record(req: object):
    """POST /api/conversation/turn: ``{id, key, question, status, reply, analysis, check, calls, dataset_version}`` for a
    turn that settled, or ``{id, key, retry: {reply, check, analysis, calls, dataset_version}}`` for its retry's outcome
    (``dataset_version``: the version of the sheets the answer read). Returns (conversation id, key, the turn or None,
    the retry or None)."""
    if not isinstance(req, dict):
        raise RequestValidationError("request must be a JSON object")
    conversation_id = _optional_id(req, "id", conversation=True)
    key = validate_turn_key(req.get("key"), field="key")
    if conversation_id is None or key is None:
        raise RequestValidationError("a turn names its conversation and its key")
    if req.get("retry") is not None:
        retry = req["retry"]
        if not isinstance(retry, dict):
            raise RequestValidationError("turn retry is invalid")
        outcome = {"reply": _turn_reply(retry.get("reply")), "check": _turn_mark(retry.get("check")),
                   "analysis": _turn_analysis(retry.get("analysis")), "calls": _turn_calls(retry.get("calls"))}
        version = _turn_version(retry.get("dataset_version"))
        if version is not None:                     # kept retries from before it was carried compare equal still
            outcome["dataset_version"] = version
        stored_json(outcome, "a turn's retry")
        return conversation_id, key, None, outcome
    status = req.get("status")
    if status not in TURN_STATUSES:
        raise RequestValidationError("turn status is invalid")
    turn = {"question": validate_question(req.get("question")), "status": status,
            "reply": _turn_reply(req.get("reply")), "analysis": _turn_analysis(req.get("analysis")),
            "check": _turn_mark(req.get("check")), "calls": _turn_calls(req.get("calls")),
            "dataset_version": _turn_version(req.get("dataset_version"))}
    stored_json(turn, "a turn")
    return conversation_id, key, turn, None


def validate_chat_request(req: object):
    """Validate and bound every client-controlled object before paid inference."""
    if not isinstance(req, dict):
        raise RequestValidationError("request must be a JSON object")
    message = validate_question(req.get("message"), field="message")
    tables = validate_tables(req.get("tables"))
    source_hash = validate_source_hash(req)
    if tables and source_hash:
        raise RequestValidationError("send tables or a source_hash, not both")

    history = req.get("history") or []
    if not isinstance(history, list):
        raise RequestValidationError("history must be a list")
    # The model sees the conversation's most recent window: at most MAX_HISTORY_ITEMS messages
    # and MAX_HISTORY_CHARS characters, starting at a user message. Rejecting a longer history
    # instead ended every conversation past twelve turns: the browser sends the whole transcript,
    # and each new message then failed with "history is too long" (Chrome pass, 2026-09-24).
    normalized_history = []
    history_chars = 0
    for item in reversed(history[-MAX_HISTORY_ITEMS:]):
        if not isinstance(item, dict) or item.get("role") not in ("user", "assistant"):
            raise RequestValidationError("history contains an invalid message")
        content = item.get("content")
        if not isinstance(content, str) or len(content) > MAX_QUESTION_CHARS:
            raise RequestValidationError("history message is too long", 413)
        history_chars += len(content)
        if history_chars > MAX_HISTORY_CHARS:
            break
        normalized_history.append({"role": item["role"], "content": content})
    normalized_history.reverse()
    while normalized_history and normalized_history[0]["role"] != "user":
        normalized_history.pop(0)

    analysis = None
    if req.get("analysis") is not None:
        try:
            analysis = validate_analysis_spec(req.get("analysis"))
        except AnalysisError as exc:
            raise RequestValidationError(str(exc)) from exc
        if analysis["action"] != "modify":
            raise RequestValidationError("chat analysis override must modify an existing analysis")

    retry = req.get("retry", False)
    if not isinstance(retry, bool):
        raise RequestValidationError("retry must be true or false")
    return (message, tables, normalized_history, _optional_id(req, "turnId"),
            _optional_id(req, "conversation_id", conversation=True),
            validate_execution_use(req.get("use")), analysis, source_hash, validate_active_sheet(req), retry,
            validate_turn_key(req.get("turnKey")))
