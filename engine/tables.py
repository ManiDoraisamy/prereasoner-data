"""The request's tables and the own-data answer over them.

A request table is {name, columns, rows} as the planner types it, plus its ``grid``: the sheet as the own-data path reads
it (``table_grid``). ``TableQuery.select_query`` is the one own-data selection: the request's grids, read as one
workbook, answered by the Decisions path (engine/program/answer.py: closed questions over options the engine built, the
decoder's programs, one choice), every candidate a typed SQL AST (engine/program/lowering.py) run on the request's SQLite
database (engine/prepared.py). ``TableQuery.serve`` runs the chosen one and builds the response; the foreign keys
(engine.relations) and the schema records, read from the cells, describe the upload to the request's links
(engine/knowledge_bridges.py) and the calculation registry. TableQuery holds no model of its own.
"""
from __future__ import annotations
import csv as _csv
import itertools
import re
from decimal import Decimal
from engine.numeric import parse_decimal, wire_decimal, wire_rows, observed_numeric_affinity, stored_as_numbers, has_integer_padding
from engine.relations import relate
from engine.request_validation import MAX_TABLE_TOTAL_CHARS, canonical_table_name
from engine.column_names import canonical_columns
from engine.sheet.payload import INDENT_LEVEL
from engine.sheet.values import digits_kept

# A cell may be as long as the request's characters: the csv module's own field limit (131,072 characters) failed a
# question on a CSV whose cell held a long text (tests/test_request_limits.py).
_csv.field_size_limit(MAX_TABLE_TOTAL_CHARS)

FORBID =re.compile(r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|replace|truncate|vacuum|with)\b", re.I)
_QUOTE_ENDS = {"'": "'", '"': '"', "`": "`", "[": "]"}


def bare_sql(sql: str) -> str | None:
    """``sql`` with every quoted name and literal emptied and every comment dropped, as SQLite reads them: inside
    '...' or "..." a doubled quote is the quote itself; `name` and [name] are names; -- runs to the line's end and
    /* to */. None when a quote or a comment never closes. What is left is the statement's own words: the guard reads
    its keywords and statement ends there, never in a header or a cell."""
    out, at, end = [], 0, len(sql)
    while at < end:
        character = sql[at]
        if character in _QUOTE_ENDS:
            close, stop = _QUOTE_ENDS[character], at + 1
            while True:
                stop = sql.find(close, stop)
                if stop < 0:
                    return None
                if close in "'\"" and sql[stop + 1:stop + 2] == close:
                    stop += 2
                    continue
                break
            out.append(character + close)
            at = stop + 1
        elif sql.startswith("--", at):
            stop = sql.find("\n", at)
            at = end if stop < 0 else stop
        elif sql.startswith("/*", at):
            stop = sql.find("*/", at + 2)
            if stop < 0:
                return None
            out.append(" ")
            at = stop + 2
        else:
            out.append(character)
            at += 1
    return "".join(out)


def qident(s):
    return '"' + str(s).replace('"', '""') + '"'


def qlit(s):
    return "'" + str(s).replace("'", "''") + "'"


def qual(t, c):
    return f'{qident(t)}.{qident(c)}'


def normalize_table_name(name):
    """Return the canonical table identifier used throughout planner ingestion."""
    return re.sub(r"\W+", "_", str(name)).strip("_") or "t"


def normalize_tables(tables):
    """Return the canonical table/row representation used by planning and execution: each table with its grid, the
    one an uploaded sheet carries, else its header and rows (``table_grid``), and the name its person gave it
    (``display_name``) where it carries one."""
    normalized = []
    for table in tables:
        original_columns = list(table["columns"])
        columns = canonical_columns(original_columns)
        rows = [row if isinstance(row, list) else [row.get(column) for column in original_columns]
                for row in table["rows"]]
        normalized.append({
            "name": normalize_table_name(table["name"]),
            "columns": columns,
            "rows": rows,
            "grid": table["grid"] if "grid" in table else table_grid(table["name"], header=original_columns, rows=rows),
            **({"display_name": table["display_name"]} if table.get("display_name") else {}),
        })
    return normalized


def tab_names(tables) -> dict[str, str]:
    """{the name the engine reads a table by, its tab on the workbook -> the name its person gave it} of the tables that
    carry one: what an answer calls each sheet (engine/program/catalog.py Catalog.titled)."""
    return {str(table["grid"]["name"]): table["display_name"] for table in tables if table.get("display_name")}


def sheets_held(tables, uploaded, conversation=None):
    """What each of the request's first ``uploaded`` tables, its uploaded sheets, holds as every question over them reads
    it: [{"sheet": the name its person gave it, "tables": [{"title", "rows", "totals", "columns", "lines"}]}], in the workbook's order. A
    sheet's tables are the compiled workbook's (engine/prepared.py prepared_workbook, the one the question's own reading
    prepares), so a title over the header, a total under the rows or a second table beside the first is told as the
    engine reads it: the first line of an uploaded sheet named the columns of 19 of 36 real sheets (2026-12-25).
    ``rows`` counts its records and ``totals`` the subtotals and totals it prints: a budget of Rent, Power and Total was
    told as two rows, where its person sees three (the review of 2026-12-27); ``title`` is the line that names the table
    where the sheet has one, else None; ``columns`` are the sheet's own, none the reading derives from them. A table the
    reading finds no header over names no column: ``columns`` is None, ``rows`` counts its lines, a title over them
    among them, and ``lines`` holds the first two as the sheet writes them. A tab of a header alone ("Task", "Owner") is
    such a table; it was told as one row of columns A and B (2026-12-25). The table a client's importer sets a tab's
    total rows aside in ("Sales summaries", its record naming the tab "Sales": web/public/lib/workbook-import.js) is no
    sheet of the person's: four sheets, one with a total, were told as five (2026-12-25)."""
    from engine.prepared import prepared_workbook
    from engine.program.catalog import KIND_TABLE

    normalized = normalize_tables(tables)
    _key, prepared = prepared_workbook(normalized, conversation)
    names = tab_names(normalized)

    def set_aside(table):
        tab = (table.get("import") or {}).get("sourceSheet")
        return bool(tab) and str(table.get("display_name") or "").startswith(f"{tab.strip()} summaries")

    sheets = [table for table, sent in zip(normalized[:uploaded], tables) if not set_aside(sent)]
    held = {str(table["grid"]["name"]): [] for table in sheets}
    written = {str(table["grid"]["name"]): table["grid"]["rows"] for table in sheets}

    def told(table):
        if table.header_rows:
            return {"title": table.name if table.name != table.tab else None, "rows": len(table.lines), "totals": len(table.printed),
                    "columns": [column.name for column in table.columns if column.col > 0], "lines": None}
        rows = sorted({int(re.search(r"\d+", address)[0]) for address, _text in table.context.titles}
                      | {line.row for line in (*table.lines, *table.printed)})
        lines = [[str(int(cell) if isinstance(cell, float) and cell.is_integer() else cell).strip()
                  for cell in written[table.tab][row - 1] if cell is not None] for row in rows[:2]]
        return {"title": None, "rows": len(rows), "totals": 0, "columns": None, "lines": [[cell for cell in line if cell] for line in lines]}

    for entry in prepared.catalog.tables:
        if entry.kind == KIND_TABLE and entry.table.tab in held and entry.table.lines:
            held[entry.table.tab].append(told(entry.table))
    return [{"sheet": names.get(tab, tab), "tables": found} for tab, found in held.items()]


def _fk_columns(fk, side):
    plural, singular = f"{side}_cols", f"{side}_col"
    return tuple(fk[plural]) if plural in fk else (fk[singular],)


def _fk_endpoint(fk, side):
    values = [qual(fk[f"{side}_table"], column) for column in _fk_columns(fk, side)]
    return values[0] if len(values) == 1 else values


DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}([ T].+)?$")      # ISO dates (sort + substr-year safe as TEXT)
# The planner's reply when no candidate reads the question (engine/answer_presentation.UNREAD_REPLY).
NO_CANDIDATE = "planner: no valid AST candidate"
PROGRAM_MODEL = "engine - Decisions path: closed questions over the sheet's programs + typed SQL AST"


def name_words(name):
    return [w for w in re.split(r"[^a-z0-9]+", str(name).lower()) if w]


def _typed(v):
    v = v.strip() if isinstance(v, str) else v
    if v in ("", None) or not isinstance(v, str) or has_integer_padding(v):
        return v
    try:
        numeric = parse_decimal(v)
        return int(numeric) if numeric == numeric.to_integral_value() and "." not in v and "e" not in v.lower() else numeric
    except ValueError:
        return v


def table_name(name, index=0):
    """Return the canonical SQL/planner name for an uploaded or saved table."""
    return canonical_table_name(name, index)


def _unquote(s):
    """A CSV's cell without the quotes that hold its text: what a formula that is one text gives with them (="0012", as a
    program writes a code that Excel is not to read as a number)."""
    s = (s or "").strip() if isinstance(s, str) else s
    if isinstance(s, str) and len(s) >= 3 and s[:2] == '="' and s[-1] == '"' and '"' not in s[2:-1].replace('""', ""):
        return s[2:-1].replace('""', '"').strip()
    if isinstance(s, str) and len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        s = s[1:-1].strip()
    return s


def _csv_lines(text):
    """A CSV text's lines, each with its line end, one at a time, as io.StringIO(text) gives them (a line ends at "\n"
    alone; "\r" stays in its line): io.StringIO holds the whole text again at four bytes a character, 386 MB for the
    96 million characters of DataBench test's 068_WorldBank_Awards (2026-12-21)."""
    start, end = 0, len(text)
    while start < end:
        stop = text.find("\n", start)
        if stop < 0:
            yield text[start:]
            return
        yield text[start:stop + 1]
        start = stop + 1


_EMPTY_LINE = []          # an empty line of a CSV, one object for all of them: a text may hold millions, and no reader changes a line


def read_csv(csv_text):
    """Parse once so planner rows, grid coordinates and upload limits use the same CSV records."""
    return [row or _EMPTY_LINE for row in _csv.reader(_csv_lines(csv_text or ""), skipinitialspace=True)]


def csv_records(csv_text):
    """A CSV's records as read_csv reads them, each with its own text, its line ends included: (text, cells). A table
    rewritten from them keeps every record it does not change byte for byte (engine/changed_rows.py)."""
    lines, start = list(_csv_lines(csv_text or "")), 0
    reader = _csv.reader(lines, skipinitialspace=True)
    for cells in reader:
        yield "".join(lines[start:reader.line_num]), cells
        start = reader.line_num


def _row_reading(text, cells):
    """The CSV as parse_rows reads it: the text stripped of its whitespace at either end. ``cells``, the text's own
    reading (read_csv), is that reading when the text opens with no whitespace: stripping its end changes only its
    last field's trailing whitespace, which every reader of a value strips (_unquote), and adds no line that holds a
    value. A text that opens with whitespace (a blank first line, an indented first cell) is read stripped."""
    text = text or ""
    if cells is not None and not text[:1].isspace():
        return cells
    return list(_csv.reader(_csv_lines(text.strip()), skipinitialspace=True))


def _row_width(g):
    return max((index+1 for row in g for index, value in enumerate(row) if value.strip()), default=0)


def _filled_lines(cells):
    """How many of a CSV's lines (read_csv) its sheet reaches: all through its last filled one."""
    return next((at for at in range(len(cells), 0, -1) if any(value.strip() for value in cells[at - 1])), 0)


def csv_shape(text, cells=None):
    """(columns, lines under the first) of the sheet csv_table reads from a CSV, counted before a row is built
    (engine/request_validation.py upload_shape_error): its lines through its last filled one, blank ones between them
    with them, as its grid holds them (table_grid) and as the importer counts a worksheet's (web/public/lib/
    workbook-import.js). Counted by its filled lines, two lines with 2,000,000 blank ones between them were 1,000
    columns' two rows, and 2,000,000,000 cells of grid (2026-12-25). A sheet with no data row builds no columns."""
    if cells is None:
        cells = read_csv(text)
    g = _row_reading(text, cells)
    width = _row_width(g) if g else 0
    if not width or not any(value.strip() for row in g[1:] for value in row):
        return 0, 0
    return width, _filled_lines(cells) - 1


def parse_rows(text, cells=None):
    """A CSV's planner columns, its canonical header, and its rows, each a list in the header's order: ([], []) when it
    holds no data row. ``cells``, the CSV's reading (read_csv), when read. A row was a dict keyed by the header, then
    copied into a list (csv_table): every row held twice while the table was built, a dict of twenty keys a row for
    the 239,462 rows of DataBench test's 068_WorldBank_Awards (2026-12-21)."""
    g = _row_reading(text, cells)
    if len(g) < 1:
        return [], []
    width = _row_width(g)
    if not width:
        return [], []
    original = g[0][:width]
    header = canonical_columns([_unquote(h) for h in original] + [None] * (width-len(original)))
    rows = []
    for r in g[1:]:
        if not any((c or "").strip() for c in r):
            continue
        rows.append([_typed(_unquote(r[index])) if index < len(r) else None for index in range(width)])
    return (header, rows) if rows else ([], [])


_PLAIN_NUMBER = re.compile(r"-?(?![1-9]\d{0,2}\.\d{3}\Z)\d+(?:\.\d+)?")     # "1.234" aside: 1,234 where a comma stands before the decimals


def sheet_cell(value):
    """A cell a sheet holds as text, as the sheet compiler is given it (engine/sheet): a plain number is a number, and
    every other text ("$1,234.50", "25%", "1,370 tons", a date, a name) stays as written for the sheet's own reader,
    which reads its number, unit, percent or day, and which of the two numbers "1.234" writes by the column it stands in
    (engine/sheet/grid.py). A cell that is not text is kept. Typed as parse_rows types a cell (_typed), "25%" would be 25
    and "$1,234.50" a bare amount; left all text, a column of small whole numbers reads as labels and the first line of
    figures joins the header. Digits a number does not give back stay as written too ("02139", an account of nineteen
    digits: engine/sheet/values.py digits_kept)."""
    if isinstance(value, str) and _PLAIN_NUMBER.fullmatch(value.strip()) and not digits_kept(value):
        return float(value)
    return value


_INDENT_MARKS = ("\n ", ", ", '" ', "\n\u00a0", ",\u00a0", '"\u00a0')


def _line_indents(csv_text, cells, imported):
    """{a CSV line's index: how far its first filled cell is indented, in characters}, the sheet compiler's row indents
    (engine/sheet/payload.py rowIndents): the spaces its text begins with, which every reader of the cells' values
    drops ("  OECD Americas" under "OECD" is a cell "OECD Americas"), and INDENT_LEVEL for each level of the cell
    indent the import record carries for the line (``indentLevels``, web/public/lib/workbook-import.js: an Excel
    cell's alignment indent, which no text holds). The spaces are counted on the CSV read with its spaces kept, line
    by line beside the reading the grid is built from (``cells``); where the two split a line differently (a space
    before a quoted cell) the line's spaces are not read."""
    out = {}
    if csv_text.startswith((" ", "\u00a0")) or any(mark in csv_text for mark in _INDENT_MARKS):
        # the spaced reading a line at a time beside the kept one, never held whole (a second reading of every cell)
        found, lines = {}, 0
        for at, row in enumerate(_csv.reader(_csv_lines(csv_text))):
            lines = at + 1
            if at >= len(cells):
                continue          # read to its end all the same: a line the reader refuses is refused as it was
            kept = cells[at]
            first = next((value for value in row if value.strip()), None) if len(row) == len(kept) else None
            if first is not None and first[0] in " \u00a0":
                found[at] = len(first) - len(first.lstrip(" \u00a0"))
        if lines == len(cells):
            out.update(found)
    for line, level, run in (imported or {}).get("indentLevels") or ():
        for at in range(line + 1, min(line + 1 + run, len(cells))):      # the record counts the lines under the header line
            out[at] = out.get(at, 0) + INDENT_LEVEL * level
    return out


class Grid(dict):
    """A sheet's grid as table_grid gives it ({"name", "rows", ...}): a dict the workbook key's memo can refer to
    without holding it (engine/prepared.py workbook_key)."""
    __slots__ = ("__weakref__",)


def table_grid(name, csv_text=None, header=None, rows=None, imported=None, cells=None):
    """The sheet the own-data path reads for one request table (engine/program/answer.py), as the sheet compiler's wire
    form of a tab (engine/sheet/payload.py), named as the table is: {"name", "rows"}. A table's own rows are not it:
    parse_rows drops blank rows and canonicalizes the header, which destroys the structure the compiler reads.

    An uploaded sheet (``csv_text``): its CSV parsed as plain rows, the blank rows between them kept and those after
    the last filled one left out, each cell unquoted as parse_rows unquotes it and given as ``sheet_cell`` gives a text
    cell, the trailing all-blank columns trimmed as parse_rows trims them; over its header line, the title lines its import record carries (``imported``, validated:
    engine/request_validation.py validate_import_metadata), each as far over it as on the sheet and each cell in its
    column's place, so the compiler reads the table's name, period and unit as it reads them on the whole sheet
    ("Fiscal Years 2020 to 2024 ($000)", web/public/lib/workbook-import.js), how far each line's first cell is
    indented (_line_indents), by which the compiler reads which line stands under which, and what its number formats show
    beside its numbers ("besideNumbers": "$" of a cell that holds 85 and shows "$85.00"). A table built from rows (``header`` and
    ``rows``: a saved reference, an enrichment table, a Spider database table, a host's rows): its header as written and
    its rows, each text cell as ``sheet_cell`` gives it: what ``normalize_tables`` gives a table that carries no grid. A
    unit the conversation states for a column (dataset semantics) rides on the grid as its "units"
    (engine/sheet/payload.py), never as a column the reading sees. ``cells``: the CSV's reading (read_csv), when read."""
    if csv_text is None:
        return Grid({"name": str(name), "rows": [list(header), *[[sheet_cell(cell) for cell in row] for row in rows]]})
    if cells is None:
        cells = read_csv(csv_text)
    width = max((index + 1 for row in cells for index, value in enumerate(row) if value.strip()), default=0)
    lines = _filled_lines(cells)
    grid = [[sheet_cell(_unquote(value)) for value in row[:width]] for row in itertools.islice(cells, lines)]
    indents = {at: indent for at, indent in _line_indents(csv_text or "", cells, imported).items() if at < lines}
    titles = (imported or {}).get("titles") or []
    place = {binding["column"]: at for at, binding in enumerate((imported or {}).get("columnBindings") or ())}
    over = 0
    if titles:
        heads = [[] for _ in range(titles[-1][0])]
        for above, line in titles:
            row = heads[len(heads) - above]
            for column, text in line:
                row.extend([""] * (place[column] + 1 - len(row)))
                row[place[column]] = sheet_cell(text)
        grid, over = [*heads, *grid], len(heads)
    beside = [[place[column], before, after, [[over + 1 + line, run] for line, run in runs]]      # the record counts the lines under the header line
              for column, before, after, runs in (imported or {}).get("besideNumbers") or ()]
    return Grid({"name": str(name), "rows": grid, **({"rowIndents": [[at + over, indent] for at, indent in sorted(indents.items())]} if indents else {}),
                 **({"besideNumbers": beside} if beside else {})})


def csv_table(csv_text, name, cells=None, imported=None):
    """An uploaded sheet's planner table and its grid, from one reading of its CSV (``cells``, read_csv, when read).
    ``imported``: (columns, rows) -> the sheet's import record, validated against the table (engine/server.py
    sheet_table), or None: the table holds it as "import", and its grid is built once, with the record's title lines
    and cell indents. The grid was built without them and then again with them, two grids of every cell at once (section
    25, L, 2026-12-21)."""
    if cells is None:
        cells = read_csv(csv_text)
    cols, rows = parse_rows(csv_text, cells)
    record = imported(cols, len(rows)) if imported is not None else None
    table = {"name": name, "columns": cols, "rows": rows, "grid": table_grid(name, csv_text, imported=record, cells=cells)}
    if record is not None:
        table["import"] = record
    return table


def table_from_rows(name, columns, rows):
    """Build a planner table from structured rows using the SAME cell typing as CSV uploads (parse_rows):
    _unquote then _typed. Without this, a saved-reference cell keeps any wrapping quotes while the same value
    uploaded as CSV is unquoted, so foreign-key discovery, which compares keys exactly as the join does, would
    drop the reference. Kept byte-identical so a master table is just another own-data table to the planner."""
    cols = canonical_columns([_unquote(None if column is None else str(column)) for column in columns or []])
    width = len(cols)
    typed_rows = []
    for row in rows or []:
        values = list(row or [])[:width]
        values += [None] * (width - len(values))
        typed_rows.append([_typed(_unquote(value)) for value in values])
    return {"name": name, "columns": cols, "rows": typed_rows}


class TableQuery:
    """The own-data reader over a request's tables. It holds no model: the schema it builds is read from the cells,
    and the Decisions path (engine/program/answer.py) reads the question."""

    # ---------- ingest + schema ----------
    def ingest(self, tables, explicit_fks=()):
        """Normalize tables without changing source row multiplicity and discover trusted joins."""
        norm = normalize_tables(tables)
        g = relate(norm, explicit_fks=explicit_fks)
        return g["tables"], g["fks"]

    def schema(self, tables, fks):
        """The planner's schema of the tables: one record per column (its affinity, whether it holds ISO dates, its
        values), the global column index, and the tables by name. Built once for equal tables (`relations.memoized`):
        each record and mapping is the caller's own copy."""
        from engine.relations import content_key, memoized, table_cells
        sch, colidx, tablemap = memoized(
            "planner_schema", lambda: (content_key(tables), repr(fks)),
            lambda: self._schema(tables), table_cells(tables))
        return [dict(column) for column in sch], dict(colidx), dict(tablemap)

    @staticmethod
    def _schema(tables):
        """Each column's record, read from its cells alone: numbers keep the affinity their stored values have
        (``observed_numeric_affinity``); a column of booleans is INTEGER, as SQLite stores them; any other column,
        and an empty one, is TEXT, so notes or formula errors among numbers never become missing numbers."""
        sch, colidx = [], {}
        for t in tables:
            rowdicts = [dict(zip(t["columns"], r)) for r in t["rows"]]
            for c in t["columns"]:
                colidx[(t["name"], c)] = len(colidx)
                vals = [rd.get(c) for rd in rowdicts]
                ne = [v for v in vals if v is not None and str(v).strip() != ""]
                if stored_as_numbers(ne):
                    aff = observed_numeric_affinity(ne)
                elif ne and all(isinstance(v, bool) for v in ne):
                    aff = "INTEGER"
                else:
                    aff = "TEXT"
                sch.append({"table": t["name"], "name": str(c), "idx": colidx[(t["name"], c)], "affinity": aff,
                            "is_date": bool(ne) and all(DATE_RE.match(str(v).strip()) for v in ne),
                            "values": vals})
        return sch, colidx, {t["name"]: t for t in tables}

    # ---------- planning ----------
    def select_query(self, question, tables):
        """Choose the query to serve for an own-data question over the request's ``tables``; returns a
        ``PoolSelection`` (engine/sql_rank.py). This is the one own-data selection: serving, the decomposition probe,
        decomposition leaves and the evaluators (the Spider evaluator, the messy benchmark, the dev replay) call it.

        The answer comes with its mark, at once and from the engine alone (owner, 2026-11-27: "never ever wait for
        neon to show engine's answer ... show only icons"): the choice's own probability of the answer puts it in one
        of four levels (engine/program/closed.py choose_answer; ``answer_check``). No other model is asked about it.

        The tables are one workbook, a tab per table in their order, each its ``grid`` (``table_grid``), prepared once
        per content (engine/prepared.py prepared_workbook), with the stock reading's vectors its conversation keeps for
        its tables (engine/prepared.py hold_sheet_vectors). In a served request the world layer's links connect it
        (engine/program/connected.py, engine/prepared.py connected_workbook): each place or entity column gains the
        knowledgebase columns it reaches, each key the other table's columns, and, when the convert question names the
        currency the question wants (engine/program/answer.py convert_target), each amount of money its amount in that
        currency. The Decisions path answers the question on the request's
        database (engine/program/answer.py), once per request (RequestDatabase.answered), naming the tab the client has
        in view (RequestDatabase.active_sheet): the stock reading and one closed-question call read the question, the
        decoder builds the programs, the verifier runs each one, one choice call weighs those that returned rows, and
        the likeliest answer is answered, warned or very likely wrong (engine/program/closed.py ERRED: nothing is
        decided, and ``erred`` holds it). No model writes a program; the retry of an erred answer (``serve``,
        engine/retry.py) is the one written query. The candidates that returned rows are the pool, each its program's
        typed AST (engine/program/lowering.py) and SQL with its read-as line as evidence. The question is read on the
        tabs' identifiers; the selection's catalog, which its answer, its steps and its read-as line are worded from,
        calls each tab as its person does (``tab_names``). A question longer than
        ONE_QUERY_WORDS words whose answer is very likely wrong asks, in an analysis, for the decomposition proposal
        (engine/decomposition.py declined_compound). Raises LLMUnavailable when a Decisions call fails."""
        from engine.prepared import hold_sheet_vectors, scratch_database
        from engine.program.answer import ERRED, WARNED, answer
        from engine.program.closed import answer_masses
        from engine.program.lowering import to_query
        from engine.program.output import read_as
        from engine.sql_ast import render_query
        from engine.sql_candidate import ScoredQuery
        from engine.sql_rank import PoolSelection

        with scratch_database() as database:
            key, prepared, wanted, spent = self.workbook(question, tables, database)
            hold_sheet_vectors(tables, database)
            store = database.program_tables(key, prepared.catalog)
            said = database.answered(key, question, lambda: answer(question, prepared, store, database.active_sheet, wanted.share if wanted is not None else None, spent))
        mass, _first = answer_masses(said.probabilities, said.listed_answers)
        scores = [mass.get(answer_id, 0.0) for answer_id in said.listed_answers]
        catalog = prepared.catalog.titled(tab_names(tables))
        lines = said.listed_read_as if catalog is prepared.catalog else [read_as(program, catalog) for program in said.listed_programs]
        pool = []
        for program, line, score in zip(said.listed_programs, lines, scores):
            query = to_query(program, prepared.catalog)
            pool.append(ScoredQuery(query, render_query(query), score, (line,)))
        ranking = tuple(sorted(range(len(pool)), key=lambda index: (-scores[index], index)))
        erred = said.kind == ERRED
        return PoolSelection(tuple(pool), ranking, None if erred else said.pick, said.mark,
                             said.pick if erred else None, said.kind == WARNED, said.uncertain, said.runner_up,
                             said.probabilities, said.listed_programs, said.listed_rows, catalog, store, wanted,
                             said.alike, said.sure, said.unheld, said.thing, said.listing, said.decided, said.stood)

    @staticmethod
    def workbook(question, tables, database):
        """(key, preparation, the currency its answer is wanted in: ``currencies``, the tokens of the calls that read which form
        of it the question needs) of the workbook ``question`` reads of the
        request's ``tables`` on the request's ``database``: compiled once per content (engine/prepared.py
        prepared_workbook); in a served request connected by its links (what its place and entity columns reach in the
        knowledgebase, the keys between its tables: connected_workbook), and, where the question wants its answer in a
        currency, each amount of money read in it; and, when it sets what one tab's rows come to against a figure of the tab
        they name ("over budget", "places left"), with that figure as a column of that tab, and when it sets several tabs
        against each other thing by thing or month by month ("our profit each month"), with a table of those
        (engine/program/answer.py totals_asked; worked_workbook). A part of a compound question reads the form its whole
        question needs (RequestDatabase.whole), one plan reading them all. The Decisions path (``select_query``) and the
        retry (``serve``, ``retry_answer``) read this one workbook."""
        from engine.prepared import connected_workbook, prepared_workbook, worked_workbook
        from engine.program.answer import totals_asked

        key, prepared = prepared_workbook(tables)
        own_key, own = key, prepared
        links = database.links(key, tables)
        wanted = None
        if links is not None:
            key, prepared = database.connected(own_key, None, lambda: connected_workbook(own_key, own, links, database.connection))
            wanted = TableQuery.currencies(question, key, prepared.catalog, own_key, own.catalog, links, database)
            if wanted is not None:
                key, prepared = database.connected(own_key, wanted.asked, lambda: connected_workbook(
                    own_key, own, links, database.connection, wanted.asked, wanted.said, wanted.days))
        plain_key, plain, whole = key, prepared, database.whole or question
        put_in = plain.catalog.amounts_put() if wanted is not None and wanted.sure else {}
        gathered, rolled, spent = database.answered(("totals", plain_key), whole, lambda: totals_asked(whole, plain, put_in))
        if rolled:
            key, prepared = database.connected(plain_key, (rolled, gathered), lambda: worked_workbook(plain_key, plain, rolled, own_key, gathered))
        return key, prepared, wanted, spent

    @staticmethod
    def currencies(question, key, catalog, own_key, own, links, database):
        """The currency ``question`` wants its answer in and what the sheet says of its own amounts (engine/program/answer.py
        Currencies), None where it wants none; ``own``, the workbook ``own_key`` as uploaded, and ``catalog``, connected.

        The path's convert question is asked where a currency may be meant: the sheet's lines give theirs, the question
        names one, or the sheet's amounts are written in some, so that a currency named in words no pattern holds ("en
        euros") is not answered with dollars. It offers each currency the amounts can be read in and the one the question's
        words name, for which there may be no rate: nothing is then converted, and the answer's record says what its amounts
        are in (engine/calculations). What the sheet says of its amounts is asked once a workbook, and only of a question
        that wants a currency; the exchange rates of its days are read then, not when its tables are prepared."""
        from engine.currency_intent import currency_intent, names_a_currency
        from engine.program.answer import Currencies, convert_said, convert_target, currencies_of
        from engine.program.connected import RATE_PREFIX, conversion_targets
        from engine.program.index import index_of
        from engine.program.language import Col

        named = currency_intent(question)
        offered = sorted({*conversion_targets(links), *((named.target,) if named is not None else ())})
        if not offered or not (any(money.currency is not None or money.code for money in links.money) or names_a_currency(question)
                               or any(index_of(table).tells_a_currency for table in own.tables)):
            return None
        said = database.answered(("convert", key), question, lambda: convert_said(question, catalog, offered, database.active_sheet))
        asked = convert_target(said)
        if asked is None:
            return None
        rates = [name for name, _type in database.catalog("exchange_rate") if name.startswith(RATE_PREFIX)]
        rate, today = f"{RATE_PREFIX}{asked.lower()}", next((money.as_of for money in links.money), None)
        if rates and today:
            database.load_rates([rate if rate in rates else rates[0]], [today])     # the currencies a rate converts from
        codes = tuple(sorted({asked, *database.rate_codes(), *(money.code for money in links.money if money.code),
                              *(code for money in links.money for _target, stated in money.sheet_rates for code, _rate in stated)}))
        columns = [Col(table.id, position) for table in own.tables for position in index_of(table).number_columns]
        held, days = database.answered(("currencies", own_key, codes), "", lambda: currencies_of(own, columns, codes))
        if rate in rates and today:
            database.load_rates([rate], sorted({today, *(min(day, today) for table_id, position in days.items() if position is not None
                                                         for day in own.table(table_id).days[position] if day)}))
        return Currencies(asked, said[asked], held, days)

    def _serve_ast(self, question, norm, tablemap):
        """Select the own-data query (``select_query``) and run it. In an analysis, as every served request is, the
        chosen program's one plan runs through both deterministic emitters on the request's database
        (``_execute_deterministic``, which records it); outside one (an evaluator, a test) the answer is the rows the
        choice read. Returns (candidate, result, error, selection); a question whose answer is very likely wrong has
        neither a candidate nor an error."""
        selection = self.select_query(question, norm)
        if selection.candidate is None:
            return None, None, None, selection
        candidate, result, err = self._run_member(selection, selection.selected, tablemap)
        return candidate, result, err, selection

    def _run_member(self, selection, index, tablemap):
        """Run pool member ``index`` of ``selection`` as ``_serve_ast`` runs the decided one: (candidate, result,
        error)."""
        from engine.deterministic.context import current_analysis_context

        candidate = selection.pool[index]
        ok, why = self.guard(candidate.sql)
        if not ok:
            return candidate, None, "guard: " + why
        context = current_analysis_context()
        try:
            if context is None:
                rows = selection.answer(index)
            else:
                _columns, rows = self._execute_deterministic(
                    tablemap, selection.trail(index, context.slug), estimated_rows=selection.estimated_rows(index),
                    names=StoreNames(selection.catalog) if selection.catalog is not None else None)
                rows = selection.shown(index, rows)
        except Exception as exc:  # execution errors are returned in the serving envelope
            return candidate, None, f"{type(exc).__name__}: {exc}"
        # A figure the answer prints as text crosses the wire as the number it is (engine/numeric.py DecimalText):
        # "180" was sent where the world routes sent 180 (owner, 2026-12-09); a cell the sheet writes another way
        # ("£5.00") stays as the sheet writes it.
        result = {"columns": list(selection.columns(index)), "rows": wire_rows(rows)}
        if context is not None:
            from engine.deterministic.context import current_execution_record
            from engine.deterministic.service import overlay_result

            record = current_execution_record()
            if record is not None and selection.catalog is not None:
                record["owed"] = selection.owed(index)
            overlay_result(record or {}, result["columns"], result["rows"], selection.order(index))
        return candidate, result, None

    def retry_answer(self, tables, question, explicit_fks=()):
        """The retry of an answer (engine/retry.py): Gemini 4 Neon writes the query over the workbook the question
        reads (``workbook``: its tables and what the request's links reach), whatever the Decisions path read, each tab
        by the name its person gave it (``tab_names``), as its reason calls it. It is
        one request, the person's Retry: a client sends it by itself, in the background, for an answer ``serve`` gave
        marked very likely wrong, after that answer is on screen, and the retry's answer takes its place (owner,
        2026-11-27). The response has ``serve``'s shape: the retry's rows and query (``check`` retried), its word that
        the sheet cannot answer the question (the one question back), or the error its query met."""
        from engine.prepared import scratch_database
        from engine.query_contract import Coverage
        from engine.retry import STANDS_IN, WITHDRAWS, retry, workbook_tables

        norm, _fks = self.ingest(tables, explicit_fks=explicit_fks)
        with scratch_database() as database:
            _key, prepared, _wanted, _spent = self.workbook(question, norm, database)
            names = tab_names(norm)
            read = workbook_tables(prepared.catalog.titled(names))
            retried = retry(question, read, self.guard, names.get(database.active_sheet, database.active_sheet))
        response = {"question": question, "sql": retried.sql or None, "valid": retried.answered, "error": None,
                    "result": None, "read_as": retried.reason or None, "model": retried_model(),
                    "tables": [{"name": table["name"], "columns": table["columns"], "n_rows": len(table["rows"])}
                               for table in norm]}
        if retried.becomes == STANDS_IN:
            response.update(result=retried_result(retried), check=retried_check(retried), coverage=Coverage(True).record())
            unit = retried_unit(retried, read)
            if unit is not None:
                response["unit"] = unit
        elif retried.becomes == WITHDRAWS:
            # The one question back. Its check says the retry ran and what it found, so a client that shows the
            # answer the retry was owed for can tell this from a retry that did not come back (no mark is drawn).
            why = retried.reason or UNANSWERABLE
            response.update({"clarify": True, "reason": why, "dropped": [], "retry": retried.record(),
                             "check": {"state": "retried", "level": None, "confidence": None, "answerable": False,
                                       "reason": why, "retry": retried.record()}})
        else:
            why = RETRY_EMPTY if retried.empty else RETRY_FAILED
            response.update(valid=False, error=why, check={"state": "erred", "level": VERY_LIKELY_WRONG, "confidence": None,
                                                           "reason": why, "retry": retried.record()})
        return response

    def settled(self, response, tables, question, explicit_fks=()):
        """``response`` (a ``serve`` answer) with the retry it is owed done here, in process: the retry of an answer
        served very likely wrong, whose answer, or word that the sheet cannot answer, takes its place; a retry that
        cannot answer leaves the served answer and its mark. A client does the same after it has shown the answer
        (web/public/lib/turn-renderer.js owesRetry; mcp_server/engine_client.py settled_query); this is for a caller in
        the engine's own process that reads one settled answer (the live suites, an evaluator)."""
        if not owes_retry(response):
            return response
        again = self.retry_answer(tables, question, explicit_fks=explicit_fks)
        return again if again.get("result") is not None or again.get("clarify") is True else response

    # ---------- guard + execute ----------
    def guard(self, sql):
        """Whether ``sql`` is one read-only SELECT: (ok, why). Its keywords and statement ends are read outside its
        quoted names and literals (``bare_sql``). Read in the whole text, a column named "Deaths with COVID-19" or
        "Last update", or a cell holding a semicolon, made the engine's own query a forbidden one: the answer the
        Decisions path chose was served as the error "guard: forbidden keyword" (3 of 152 fresh dev questions as
        served, each right in the replay, which runs no guard; 2026-11-28)."""
        s = sql.strip().rstrip(";")
        bare = bare_sql(s)
        if bare is None:
            return False, "a quote or a comment never closes"
        if ";" in bare:
            return False, "multiple statements"
        if not re.match(r"(?is)\s*select\b", bare):
            return False, "not a SELECT"
        if FORBID.search(bare):
            return False, "forbidden keyword"
        return True, "ok"

    def execute(self, tablemap, sch, sql, query=None, deterministic_plan=None, names=None):
        """Run one query on the request's database (engine/prepared.py), outside a served request on a database of
        its own: a deterministic plan through both programs (``_execute_deterministic``), else the query in the
        exact decimal dialect."""
        from engine.prepared import scratch_database
        from engine.sql_ast import SetQuery, SQLType, render_query, value_type

        with scratch_database() as database:
            con = database.load(tablemap, sch)
            if deterministic_plan is not None:
                return self._execute_deterministic(tablemap, deterministic_plan, names=names)
            execution_sql = render_query(query, dialect="sqlite_decimal") if query is not None else sql
            cur = con.execute(execution_sql)
            rows = cur.fetchall()
            columns = [d[0] for d in cur.description]
        if query is not None:
            output = query.left if isinstance(query, SetQuery) else query
            types = [value_type(item.expression) for item in output.select]
            normalized = []
            for row in rows:
                values = []
                for index, value in enumerate(row):
                    if index < len(types) and types[index] in {SQLType.INTEGER, SQLType.REAL} and isinstance(value, str):
                        try:
                            value = wire_decimal(parse_decimal(value, enforce_input_bounds=False))
                        except ValueError:
                            pass
                    values.append(value)
                normalized.append(tuple(values))
            rows = normalized
        return columns, rows

    def _execute_deterministic(self, tablemap, plan, knowledgebase_release=None, labels=None, estimated_rows=None,
                               names=None):
        """Run a served plan through both emitters on the request's database. ``labels`` resolves knowledgebase
        entities to their labels for display (docs/SHEETS_AS_REASONING.md rule 5); a plan that reads the
        knowledgebase cannot be shown without it, so every world trail passes it here, the one executor they
        share. ``estimated_rows``: the rows the plan reads, when its tables are not the request tables of
        ``tablemap`` (the own-data path's, engine/program/store.py). ``names``: the own-data path's store as the
        request names it (StoreNames), for its trail's display."""
        from sqlalchemy import create_engine
        from sqlalchemy.pool import StaticPool

        from engine.analysis import analysis_input_hash
        from engine.config import (APP_ENV, deterministic_execution_mode, deterministic_persist_generated,
                                   deterministic_python_row_limit)
        from engine.deterministic.context import current_analysis_context, set_execution_record
        from engine.deterministic.service import DeterministicAnalysis
        from engine.prepared import SharedConnection, current_database

        context = current_analysis_context()
        if context is None:
            raise RuntimeError("deterministic execution requires a named-analysis context")
        if labels is None and any(table.schema == "knowledgebase" for table in plan.tables):
            raise RuntimeError("a plan that reads the knowledgebase needs its entity labels")
        database = current_database()
        if database is None:
            raise RuntimeError("deterministic execution runs on the request's database")
        shared = SharedConnection(database.connection)
        engine = create_engine("sqlite+pysqlite://", creator=lambda: shared, poolclass=StaticPool)
        result = DeterministicAnalysis(
            plan,
            conversation_schema="main",
            dataset_version=context.dataset_version or analysis_input_hash(list(tablemap.values())),
            knowledgebase_release=knowledgebase_release,
            labels=labels,
            names=names,
        ).run(
            engine,
            mode=context.execution_mode or deterministic_execution_mode(),
            estimated_rows=estimated_rows if estimated_rows is not None else sum(
                len(tablemap[name].get("rows") or ())
                for name in {
                    table_name
                    for view in plan.views
                    if hasattr(view, "tables")
                    for table_name in view.tables
                }
                if name in tablemap
            ),
            python_row_limit=deterministic_python_row_limit(),
            app_env=APP_ENV,
            persist_generated=deterministic_persist_generated(),
            conversation_id=context.conversation_id,
            revision=context.revision,
        )
        execution_record = result.record()
        if result.source_lineage is not None:
            execution_record["source_lineage"]["input_order"] = database.source_row_snapshots(tablemap)
        set_execution_record(execution_record)
        shown = result.output_rows()
        if shown:
            columns = list(shown[0])
        else:
            columns = list(plan.view_columns()[str(plan.output)])
        rows = [tuple(row.get(column) for column in columns) for row in shown]
        return columns, rows

    def serve(self, tables, question, explicit_fks=()):
        """tables: [{name, columns, rows, grid}]. The own-data answer to ``question`` (``select_query``), run on the
        request's database, as the response the web UI, the world layer's delegate and the evaluators read."""
        from engine.llm import LLMUnavailable
        from engine.prepared import scratch_database
        norm, fks = self.ingest(tables, explicit_fks=explicit_fks)
        sch, colidx, tablemap = self.schema(norm, fks)
        declined = check = None
        from engine.decomposition import revises_decomposition

        with scratch_database():
            try:
                # A long question revising a decomposed analysis is decomposed again, never read as one query.
                candidate, result, err, selection = ((None, None, None, None) if revises_decomposition(question)
                                                     else self._serve_ast(question, norm, tablemap))
            except LLMUnavailable:
                raise                                # the path does not answer from a reading the API did not make
            except Exception as exc:
                candidate, result, selection = None, None, None
                err = f"{type(exc).__name__}: {exc}"
            if candidate is None and err is None:
                # The likeliest answer is very likely wrong (engine/program/closed.py ERRED): a long question asks, in
                # an analysis, for its decomposition; any other is owed its retry (engine/retry.py), never asked
                # back. The likeliest reading is served at once, marked very likely wrong (owner, 2026-11-27: the
                # answer first; a wrong answer changed to the right one in view is the reasoning shown): the client
                # that shows it asks the retry in the background (``retry_answer``), and the retry's answer replaces
                # this one, or says the sheet cannot answer the question (the one question back).
                from engine.decomposition import declined_compound
                from engine.deterministic.context import current_analysis_context

                if current_analysis_context() is not None:
                    declined = declined_compound(selection, question)
                if declined is None:
                    likeliest = selection.pool[selection.erred] if selection.erred is not None else None
                    if likeliest is not None:
                        candidate, result, err = self._run_member(selection, selection.erred, tablemap)
                        check = {"state": "erred", "level": VERY_LIKELY_WRONG, "confidence": _rounded(selection.confidence),
                                 "reason": erred_reason(read_as_of(likeliest), selection.confidence, selection.unheld)}
                    else:
                        err = NO_CANDIDATE
                        check = {"state": "erred", "level": VERY_LIKELY_WRONG, "confidence": None,
                                 "reason": erred_reason(None, None)}
        sql = candidate.sql if candidate is not None else None
        computation = None
        if candidate is not None:
            index = selection.selected if selection.selected is not None else selection.erred
            # The evidence names the columns as the request names them (``request_named``): the grain a total is
            # computed per is "bank → country" on "deposits", not c3_f on _t0, and the result's provenance reads it.
            from engine.calculations import describe_computation
            computation = request_named(describe_computation(candidate.query, selection.order(index)), selection.catalog)
        response = {
            "question": question,
            "sql": sql,
            "valid": result is not None and err is None,
            "error": err,
            "result": result,
            "tables": [{
                "name": table["name"], "columns": table["columns"],
                "n_rows": len(table["rows"]),
            } for table in norm],
            "fks": [{
                "from": _fk_endpoint(fk, "from"),
                "to": _fk_endpoint(fk, "to"),
                "conf": fk["conf"],
            } for fk in fks],
            "join": None,
            "schema": [{
                "table": column["table"], "name": column["name"], "affinity": column["affinity"],
            } for column in sch],
            "tokens": [],
            "ast": repr(candidate.query) if candidate is not None else None,
            "candidate_count": len(selection.pool) if selection is not None else 0,
            "evidence": list(candidate.evidence) if candidate is not None else [],
            "features": {},
            "computation": computation.record() if computation is not None else None,
            "selection": selection.record() if selection is not None else None,
            "read_as": read_as_of(candidate) if candidate is not None else None,
            "model": PROGRAM_MODEL,
        }
        if check is not None:
            response["check"] = check
        if candidate is not None:
            # The Decisions path chose this reading of the whole question: it is the own-data planner's certificate
            # (engine/knowledge_query.py keeps its residual wording gate for the routes without one).
            from engine.query_contract import Coverage
            response['coverage'] = Coverage(True).record()
            if check is None:
                response["check"] = answer_check(selection, candidate)
            # The lines the answer leaves out because the cell its link reads matched nothing are said, by name.
            from engine.program.connected import unmatched
            missed = unmatched(selection.catalog, selection.programs[index]) if index is not None and selection.programs else None
            if missed is not None:
                response["unmatched"] = missed
            # how the reply writes a one-cell answer: a share of a whole as a percentage (0.3 is stated as 30%), a year or
            # a code as it is
            from engine.program.output import reply_unit
            from engine.sql_ast import share_output
            unit = ("percent" if share_output(candidate.query) else
                    reply_unit(selection.programs[index], selection.catalog, selection.thing) if index is not None and selection.programs else None)
            if unit is not None:
                response["unit"] = unit
            # What the answer made of a currency its question names: its amounts are read in it, are in it as they stand, or
            # are in another and stay unserved (engine/calculations/registry.py assess_currency).
            from dataclasses import replace

            from engine.calculations.registry import assess_currency, attach_calculation_evidence
            from engine.program.connected import amounts_read
            if index is not None and selection.programs:
                attach_calculation_evidence(response, assess_currency(question, replace(
                    computation, amounts=amounts_read(selection.catalog, selection.programs[index], selection.converts, missed))))
        from engine.deterministic.context import current_execution_record
        deterministic = current_execution_record()
        if deterministic is not None:
            response["sql"] = deterministic["final_sql"]
            response["views"] = deterministic["views"]
            response["deterministic"] = {
                key: value for key, value in deterministic.items()
                if key not in {"views", "final_sql"}
            }
        elif declined is not None:
            response["decomposition_required"] = declined
        return response


def request_named(evidence, catalog):
    """``evidence`` (engine/calculations describe_computation of a Decisions-path query, which reads the request's store
    tables) with each store column named as the request names it (engine/program/store.py request_name), as the answer's
    records and its result's badges name it, not as c1_n on _t0."""
    from dataclasses import fields, is_dataclass, replace

    from engine.calculations.core import PredicateFact
    from engine.program.store import request_name
    from engine.sql_ast import ColumnRef

    def renamed(node):
        if isinstance(node, ColumnRef):
            table, name = request_name(catalog, node.table, node.name)
            return replace(node, table=table, name=name)
        if isinstance(node, PredicateFact):
            table, column = request_name(catalog, node.table, node.column)
            return replace(node, table=table, column=column)
        if isinstance(node, (tuple, list, frozenset)):
            return type(node)(renamed(item) for item in node)
        if is_dataclass(node) and not isinstance(node, type):
            return replace(node, **{field.name: renamed(getattr(node, field.name)) for field in fields(node) if field.init})
        return node

    return evidence if evidence is None or catalog is None else renamed(evidence)


RATES_SHEET = "exchange rates"     # the trail's rates sheet, as the client names its step (turn-renderer.js stepLabel)


class StoreNames:
    """The own-data path's store tables (engine/program/store.py) as the request names them, for its trail
    (docs/SHEETS_AS_REASONING.md rules 2, 5 and 7): a stage over the store showed `_t0__c3_f` badged as calculated,
    its folds ("france") and a label "where c3_f = 'france'". A position's column is named by its header ("city →
    country") and badged as the upload's, or as the knowledgebase's where the request's links reach it
    (Catalog.reached: Wikidata's for an entity's fact, the European Central Bank's for an amount in another currency);
    a column a key holds from another request table is that table's ("customers", "tier"); a fold is spelled as the
    sheet writes it; a line's own column (its role, its label, its place) is the engine's. The trail's sides of a store
    table (store.py trail_table) are named as the table's own columns, and each converted column's rate and the
    rate's day as the conversion's. A table the engine laid out anew (engine/sheet/arranged.py) is its upload's: its cells
    are badged by the tab they stand on, a change computed from two of them as computed, and a later stage that reads it
    names its rearranged sheet (``arranged``). For display only: both programs keep the store's names and folds (rule 1),
    as an entity's QID is kept."""

    # a line's own store columns (engine/program/store.py LINE_LAYOUT) and the row id SQLite gives each line
    # a line's place reads "row position", as a filter on it does ("row position > 3"): an anchored reading's step read
    # "where line > line" (the census of the program forms' sheets, 2026-12-16)
    _LINE = {"_line": "row position", "_role": "line kind", "_label": "line label", "_label_len": "line label length",
             "_section_path": "section path", "rowid": "row"}
    # the heading a line stands under is the sheet's own text, not the store's: a stage holds it only where the answer
    # reads it, and its sheet shows it, headed as the Result heads it. "The highest Amount under each heading" showed a
    # sheet of two figures and no heading beside either (2026-12-25)
    HEADING = ("_section_text", "_section")
    # a table's melted view (engine/program/store.py peers_table), one row per line and column: its sheet shows the
    # column each cell is under and the cell; the cell's text and the column's place are the store's, as a line's own
    # columns are. A peer rank's sheets showed `_t0_peers_` and "_role = 'record'" (the census of the program forms'
    # sheets, 2026-12-16)
    PEERS = {"_name": "column", "_n": "cell", "_f": "cell text", "position": "column place"}
    PEERS_SHOWN = ("_name", "_n")

    def __init__(self, catalog, plan=None):
        self.catalog = catalog
        self._moment_texts: dict[tuple[str, int], dict[str, str]] = {}     # a date column whose moments a sheet shows -> CatalogTable.moment_texts
        self._through = self._sides_through(plan) if plan is not None else {}

    def of_plan(self, plan) -> "StoreNames":
        """These names for the sheets of ``plan``, whose sides (store.py trail_table) say which tables a key reaches
        twice."""
        return StoreNames(self.catalog, plan)

    def _sides_through(self, plan) -> dict[tuple[str, int, bool], str]:
        """{(a side's store table, position, whether it is the key a column of the side's own table is into the same table:
        store.py key_column) -> the key the side is reached through, as the request names it} for each
        side of ``plan`` that holds a table reached by two chains of keys or more, and for each side whose chain passes
        through such a table: the orders' Plan and the customers' Tier both key the tiers, and a reading of both
        discounts showed two columns headed "tiers: Discount" and a filter "where Discount = '10' and Discount = '5'"
        (the Accuracy review's outside cases C3 and D3, 2026-12-16); with the customers reached twice (the customer
        and the referrer), the referrer's tier's Discount, the tiers reached once, read on the total's sheet as the
        customer's (Q2). Each column there is headed by its key ("Discount (Plan)", "Discount (Referrer → Tier)"), its
        badge still the table it is a line of; a table reached by one chain through tables reached once keeps its own
        names. A side that holds lines of the table itself, a person's boss on the same list, is reached twice too, by
        no key and by one: its columns showed "Reports to → Name" as a column of the upload, which has none
        (2026-12-25)."""
        from engine.program.store import READ, key_column, position_of, trail_of

        sides = []
        doubled: set[tuple[str, str]] = set()      # (store table id, request table) reached by two chains or more
        for spec in plan.tables:
            side = trail_of(spec.name)
            if side is None or side[1] not in self.catalog.by_id and side[1] != READ or side[0] not in self.catalog.by_id:
                continue
            table_id, part = side
            held = self.catalog.table(table_id)
            columns = sorted({(position, column.name == key_column(position)) for column in spec.columns if (position := position_of(column.name)) is not None
                              and position < len(held.table.columns)})
            # a column read out of a cell a key reaches stands on a sheet of its own (store.py READ), headed as the cell is
            parts = {part} if part != READ else {self.catalog.owner(table_id, position)[0] for position, _key in columns if self.catalog.hops(table_id, position)}
            for part in sorted(parts):
                chains = {(position, key): self._chain(table_id, position, part, key) for position, key in columns
                          if side[1] != READ or self.catalog.hops(table_id, position) and self.catalog.owner(table_id, position)[0] == part}
                sides.append((spec.name, table_id, part, chains))
                if len(set(chains.values())) > 1 or part == table_id:
                    doubled.add((table_id, part))
        through: dict[tuple[str, int, bool], str] = {}
        for name, table_id, part, chains in sides:
            held = self.catalog.table(table_id)
            keys = {self._chain(table_id, key, part, True): key for key in range(len(held.table.columns))
                    if (parent := self.catalog.parent(table_id, key)) is not None and parent[0] == part or self.catalog.passes_on(table_id, key, part) is not None}
            for column, chain in chains.items():
                passed = {self.catalog.parents[hop][0] for hop in chain[:-1] if hop in self.catalog.parents}
                if ((table_id, part) in doubled or any((table_id, other) in doubled for other in passed)) and chain in keys:
                    through[(name, *column)] = held.column_name(keys[chain])
        return through

    def _reaching(self, table: str, held, position: int, key: bool = False) -> list[str] | None:
        """[table, header] of the column whose cells reach the side of a key's table that store table ``table`` is, for
        the side's key column at ``position``, as the sheet heads it (the key's own table's column, _named, with its own
        key where its side is headed by one); None for every other column. The sheet contract reads each side's key
        against it: a side under another key's heading, or one order beside another customer's line of the same
        Region, was a line of its table all the same (the Accuracy review, 2026-12-16)."""
        from engine.program.store import trail_of, trail_table

        side = trail_of(table)
        parent = self.catalog.parent(held.id, position)
        if side is not None and key and (chain := self.catalog.passes_on(held.id, position, side[1])) is not None:     # the key of the table before it, as that table's side heads it
            owner = chain[-1][0]
            beside = self.catalog.passes_on(held.id, position, owner) is not None or self.catalog.keys_again(held.id, position, owner)
            words, (tab, name) = self._through.get((trail_table(held.id, owner), position, beside)), self._named(held, position, owner, None, True)
            return [tab, f"{name} ({words})" if words else name]
        if side is None or side[1] not in self.catalog.by_id or parent is None or parent[0] != side[1] or self.catalog.keys_again(held.id, position, side[1]) and not key:
            return None
        owner_id, at = self.catalog.owner(held.id, position)
        if owner_id == held.id:
            return [held.sheet_name, held.column_name(position)]
        owner = self.catalog.table(owner_id)
        words = self._through.get((trail_table(held.id, owner_id), position, False))
        return [owner.sheet_name, f"{owner.column_name(at)} ({words})" if words else owner.column_name(at)]

    def _chain(self, table_id: str, position: int, part: str, key: bool = False) -> tuple:
        """The chain of keys by which ``table_id``'s column at ``position`` stands on the side of request table ``part``:
        a key into it, its hops and itself; a column that restates one of the table's, its key's; a column it holds,
        its hops (Catalog.hops), one of its own that keys it again among them, but for the ``key`` it is there
        (store.py key_column)."""
        parent = self.catalog.parent(table_id, position)
        if key and (chain := self.catalog.passes_on(table_id, position, part)) is not None:
            return chain
        if parent is None or parent[0] != part or not key and self.catalog.keys_again(table_id, position, part):
            restated = self.catalog.restates(table_id, position, part)
            if restated is None:
                return self.catalog.hops(table_id, position)
            position = restated[0]
        return (*self.catalog.hops(table_id, position), self.catalog.owner(table_id, position))

    def _held(self, table: str):
        from engine.program.store import items_of, peers_of, table_id_of, trail_of

        if not table.startswith("_"):
            return None
        side = trail_of(table) or items_of(table)
        return self.catalog.by_id.get(side[0] if side is not None else peers_of(table) or table_id_of(table))

    def _own(self, table: str) -> dict[str, str]:
        """{a column store table ``table`` holds of each line, not of a position -> its name}: a line's own columns,
        on a melted view each cell's column and the cell (PEERS), and beside a list's items each item, named as the
        Result names its groups (output.py)."""
        from engine.program.store import ITEM, items_of, peers_of

        items = items_of(table)
        if items is not None:
            return {**self._LINE, ITEM: f"item of {self.catalog.table(items[0]).column_name(items[1])}"}
        return {**self._LINE, **self.PEERS} if peers_of(table) else self._LINE

    def peer_column(self, table: str, position: int) -> str | None:
        """The column at ``position`` of the table melted view ``table`` holds the cells of, as its cells name it."""
        from engine.program.store import peers_of

        held = self._held(table) if peers_of(table) else None
        return held.column_name(position) if held is not None and 0 <= position < len(held.table.columns) else None

    def _rate(self, table: str, column: str):
        """(converted position, "rate" or "day", Rates) of a trail rates table's column, else None."""
        from engine.program.store import RATES, rate_of, trail_of

        side, rate = trail_of(table), rate_of(column)
        if side is None or side[1] != RATES or rate is None:
            return None
        read = self.catalog.conversions.get((side[0], rate[0]))
        return None if read is None else (rate[0], rate[1], read)

    def _figure(self, table: str, column: str) -> tuple[int, str, str] | None:
        """(the change's position, "now" or "was", its name) of a column of the figures a change is computed from (store.py
        ensure_figures): "Revenue" beside "Revenue, the year before"; None for every other column."""
        from engine.program.store import FIGURES, figure_of, trail_of

        side, figure = trail_of(table), figure_of(column)
        if side is None or side[1] != FIGURES or figure is None:
            return None
        step = self.catalog.table(side[0]).steps[figure[0]]
        return (*figure, step.figure if figure[1] == "now" else f"{step.figure}, {step.before}")

    def arranged(self, table: str) -> str | None:
        """The store table of the lines store table ``table`` holds, itself, a side or a melted view of it, where the
        engine laid them out anew: its rearranged sheet shows them. None for every other table."""
        from engine.program.store import sql_table

        held = self._held(table)
        return None if held is None or held.layout is None else sql_table(held.id)

    def arranged_label(self, table: str) -> str:
        """What a rearranged sheet did to the upload, its step's label: "each column of Table 20 a line"."""
        return self._held(table).layout.said

    def _named(self, held, position: int, side: str | None = None, restated: tuple[int, int] | None = None, key: bool = False) -> tuple[str, str]:
        """(sheet, column name) of ``held``'s column at ``position``: a column a key holds from another request table by
        the table's own column it holds (Catalog.owner: the customers' Tier, a key into the tiers, is the customers'),
        any other, the key itself among them, by its own table's; on the side of a key's table (``side``, that table's
        id: store.py trail_table) the key into it, of this table's or one a key holds (Catalog.parent), by that table's
        own key, and a column there that restates one of this table's by the other table's own (``restated``:
        _restated)."""
        from engine.program.language import Col

        if restated is not None:
            key, at = restated
            other = self.catalog.table(self.catalog.parents[(held.id, key)][0])
            return other.sheet_name, other.column_name(at)
        parent = self.catalog.parent(held.id, position) if side is not None else None
        if parent is not None and parent[0] == side and (key or not self.catalog.keys_again(held.id, position, side)):
            other = self.catalog.table(parent[0])
            return other.sheet_name, other.column_name(parent[1])
        if key and side is not None and (chain := self.catalog.passes_on(held.id, position, side)) is not None:
            other = self.catalog.table(side)
            return other.sheet_name, other.column_name(self.catalog.parents[chain[-1]][1])
        if held.table.columns[position].col == -1:
            owner_id, owner = self.catalog.owner(held.id, position)
            owner_table = self.catalog.table(owner_id)
            if (owner_id != held.id or side == held.id) and not self.catalog.reached(Col(held.id, position)):
                return owner_table.sheet_name, owner_table.column_name(owner)
        return held.sheet_name, held.column_name(position)

    def _side(self, table: str) -> str | None:
        """The request table whose side of the trail store table ``table`` is (store.py trail_table), or None."""
        from engine.program.store import trail_of

        side = trail_of(table)
        return side[1] if side is not None and side[1] in self.catalog.by_id else None

    def _restated(self, table: str, held, position: int) -> tuple[int, int] | None:
        """(the key, the other table's column) where store table ``table`` is the side of a key's table whose own
        column stands for ``held``'s column at ``position`` there (Catalog.restates); None on every other table."""
        from engine.program.store import trail_of

        side = trail_of(table)
        return None if side is None else self.catalog.restates(held.id, position, side[1])

    def column(self, table: str, column: str) -> str | None:
        """``column`` of store table ``table`` as the request names it; None for a table that is no store table."""
        from engine.program.store import position_of

        held = self._held(table)
        if held is None:
            return None
        rate, figure = self._rate(table, column), self._figure(table, column)
        if rate is not None:
            return self._rate_name(held, *rate)
        if figure is not None:
            return figure[2]
        from engine.program.store import characters_column, key_column, words_column

        if column in self.HEADING:
            from engine.program.catalog import SECTION_NAME

            return SECTION_NAME
        position = position_of(column)
        if position is None or position >= len(held.table.columns):
            return self._own(table).get(column, column)
        key = column == key_column(position)
        named = self._named(held, position, self._side(table), self._restated(table, held, position), key)[1]
        if (table, position, key) in self._through:
            named = f"{named} ({self._through[(table, position, key)]})"
        from engine.program.output import grouped_name
        from engine.program.store import group_grain, hour_column

        # a time column's hour of the day is a figure of its own, named as the Result names its groups (output.py):
        # "which hour of the day has the most respondents by submitted at" had no column of hours (2026-12-23)
        if column == hour_column(position):
            return f"hour of the day of {named}"
        # and so is a column's group no column lists ("quarter of Date", "range of Age (10 wide)"), 2026-12-25
        grain = group_grain(column)
        if grain is not None:
            return grouped_name(named, grain)
        # a text column's number of words or of characters is a figure of its own, named as the Result names it
        # (output.py): a Words rank's sheet headed the count 7 "Notes" (the census of the program forms' sheets,
        # 2026-12-16), and a length's the count 81 "Name" (2026-12-23)
        if column == characters_column(position):
            return f"number of characters of {named}"
        return f"number of words of {named}" if column == words_column(position) else named

    def _rate_name(self, held, position: int, part: str, read) -> str:
        name = held.column_name(position)
        return f"{name} rate" if part == "rate" else f"{name} rate date"

    def provenance(self, table: str, column: str) -> dict | None:
        """The badge of ``column`` (engine/provenance.py's record), or None for a table or column that is no store's."""
        from engine.program.language import Col
        from engine.program.store import ITEM, characters_column, items_of, key_column, position_of, words_column

        held = self._held(table)
        if held is None:
            return None
        rate = self._rate(table, column)
        if rate is not None:
            name = self._rate_name(held, *rate)
            if rate[2].sheet:
                return {"kind": "input", "source": "upload", "table": held.sheet_name, "column": name}
            # the European Central Bank's rate is no column of the upload: its chip is the sheet it was looked up on
            # (the client's "exchange rates" step; the outside review of U1, 2026-12-15)
            return {"kind": "reference", "source": "European Central Bank", "table": RATES_SHEET, "column": name,
                    "operation": "knowledgebase lookup"}
        figure = self._figure(table, column)
        if figure is not None:
            return {"kind": "input", "source": "upload", "table": held.sheet_name, "column": figure[2]}
        if column in self.HEADING:
            return {"kind": "input", "source": "upload", "table": held.sheet_name, "column": self.column(table, column)}
        position = position_of(column)
        if position is None or position >= len(held.table.columns):
            own = self._own(table)
            if column not in own:
                return None
            if column == ITEM:     # one of the things its line's cell lists
                return {"kind": "derived", "source": "Prereasoner", "column": own[column], "operation": "item",
                        "inputs": [held.column_name(items_of(table)[1])]}
            # a melted view's cells are badged as such, headed by their name as a line's own columns are
            # (web/public/lib/workbook.js splitCol, tests/test_datasets.py _header)
            return {"kind": "derived", "source": "Prereasoner", "column": own[column],
                    "operation": "line" if column in self._LINE else "cells"}
        from engine.sheet.names import TAB_NAME

        if column == key_column(position) and self._side(table) is not None and self.catalog.passes_on(held.id, position, self._side(table)) is not None:
            # the key of a table reached on through another's: that table's own cell, whatever this table's key is
            (tab, name), through = self._named(held, position, self._side(table), None, True), self._through.get((table, position, True))
            return {"kind": "input", "source": "upload", "table": tab, "column": f"{name} ({through})" if through else name, **({"through": through} if through else {}),
                    "reached_by": self._reaching(table, held, position, True)}
        if held.merges_tabs and held.table.columns[position].role == TAB_NAME:     # the tab each line came from: no column of any of them
            return {"kind": "derived", "source": "Prereasoner", "column": held.column_name(position), "operation": "tab", "inputs": list(held.sheets)}
        if held.layout is not None and held.layout.tabs and held.table.columns[position].col >= 0:     # what a line of a table gathered from several tabs is of: a name that stands in any of them, or the month their days fall in
            return {"kind": "derived", "source": "Prereasoner", "column": held.column_name(position), "operation": "gathered", "inputs": list(held.layout.tabs)}
        if position in held.stepped:     # a change: computed from two cells of the upload, and no cell of it
            return {"kind": "derived", "source": "Prereasoner", "column": held.column_name(position), "operation": "change"}
        if held.layout is not None and held.layout.tallied and held.table.columns[position].col == held.layout.beside:
            # the number in the brackets after an item, 1 beside one with none: read from the upload's cells, not one of them
            return {"kind": "derived", "source": "Prereasoner", "column": held.column_name(position), "operation": "tally"}
        restated, key = self._restated(table, held, position), column == key_column(position)
        tab, name = self._named(held, position, self._side(table), restated, key)
        through = self._through.get((table, position, key))
        if through is not None:     # the key a side of a table reached twice is reached through (_sides_through)
            name = f"{name} ({through})"
        from engine.program.store import group_grain, hour_column

        if column == hour_column(position):     # read from the upload's cells, not one of them
            return {"kind": "derived", "source": "Prereasoner", "column": self.column(table, column), "operation": "hour"}
        if group_grain(column) is not None:
            # told by the value beside it ("18-30" by the 24, "2024-Q1" by the day), no cell of the upload
            return {"kind": "derived", "source": "Prereasoner", "column": self.column(table, column), "operation": "group", "inputs": [name]}
        if column in (words_column(position), characters_column(position)):     # counted from the upload's cells, not one of them
            return {"kind": "derived", "source": "Prereasoner", "column": self.column(table, column), "operation": "words" if column == words_column(position) else "characters"}
        read = self.catalog.read_out(Col(held.id, position)) if restated is None else None
        if read is not None:     # read out of the upload's cells, beside which it stands, not one of them
            owner = self.catalog.table(read[0])
            cells = [owner.column_name(at) + (f" ({through})" if through else "") for at in owner.columns[read[1]].of]
            if owner.columns[read[1]].rolled:     # what the rows of another tab that name this one come to
                return {"kind": "derived", "source": "Prereasoner", "column": name, "inputs": cells, **({"through": through} if through else {}), "operation": owner.columns[read[1]].rolled}
            return {"kind": "derived", "source": "Prereasoner", "column": name, "inputs": cells, **({"through": through} if through else {}),
                    "operation": "read from " + (" or " if owner.columns[read[1]].either else " and ").join(cells) + (" and the sheet's notes" if not owner.columns[read[1]].path else "")}
        if not self.catalog.reached(Col(held.id, position)) or restated is not None:
            # a column a key's side restates is the other table's own column, its cells the upload's: never the
            # conversion or the lookup of the column it restates
            reaching = self._reaching(table, held, position, key)
            return {"kind": "input", "source": "upload", "table": tab, "column": name, **({"through": through} if through else {}),
                    **({"reached_by": reaching} if reaching else {})}
        root_id, root = self.catalog.identities.get((held.id, position), (held.id, position))
        money = bool(self.catalog.table(root_id).columns[root].unit)
        converted = (held.id, position) in self.catalog.conversions
        return {"kind": "reference", "source": "European Central Bank" if money else "Wikidata", "table": tab,
                "column": name, "operation": "amount × rate" if converted else "knowledgebase lookup", **({"through": through} if through else {})}

    def value(self, table: str, column: str, value):
        """``value`` of ``column`` as the sheet writes it: a fold in its spelling, a tab by the name its
        person gave it (CatalogTable.tab_name); a moment as its day and the time of day
        its column writes, with seconds where the column writes some and a day alone as the day; of a table laid out anew,
        a percent as the upload and the Result write it ("73.5%", a change of "25%": the store's 0.25 under "percent
        change" read as a quarter of a percent, 2026-12-25); a time as its column's cells write one (9.4167 hours are
        9:25); a day or a month of a column written without a year in its own words ("May 2", "May"), the year it stands
        in (Column.no_year) being none of the sheet's; a month of any year, the 8 of a date column's day, by its name, as
        the Result names it; the first day of a month a cell writes as that cell writes it ("Dec 2025"); any other cell as
        it is."""
        from engine.program.execute import day_words, month_names
        from engine.program.store import LABEL, LINE, day_column, fold_column, number_column, position_of, text_column
        from engine.sheet.values import parse_number

        held = self._held(table)
        if held is not None and column == LINE and isinstance(value, int) and not isinstance(value, bool):
            return value + 1     # a line's place as a filter on it reads it ("row position > 3"), counted from 1
        if held is not None and column == LABEL and isinstance(value, str) and value:
            return next((line.label for line, folded in zip(held.lines, held.label_folds) if folded == value), value)
        if held is not None and column in self.HEADING and isinstance(value, str):
            return next((text for text, folded in zip(held.section_texts, held.section_folds) if folded == value), value)
        position = position_of(column)
        if held is None or position is None or position >= len(held.columns) or value is None:
            return value
        if self.timed(table, column):
            if (held.id, position) not in self._moment_texts:
                self._moment_texts[(held.id, position)] = held.moment_texts(position)
            return self._moment_texts[(held.id, position)].get(str(value), value)
        if held.layout is not None and column in (text_column(position), fold_column(position), number_column(position)):
            read = parse_number(str(value))
            written = held.percent_written(position, read.value) if read is not None else None
            if written is not None:
                return written
        if column == number_column(position) and position in held.durations and isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
            return held.time_text(position, float(value))
        if column == day_column(position) and isinstance(value, int) and not isinstance(value, bool):
            return month_names(held, position, value)[0]
        if column == day_column(position) and held.columns[position].no_year:
            day = str(value)
            return month_names(held, position, int(day[5:7]))[0] if len(day) == 7 else day_words(held, position, day)
        if column == day_column(position) and value is not None and held.writes_periods(position):
            return held.period_text(position, str(value))
        if not isinstance(value, str):
            return value
        if column != fold_column(position):
            return held.tab_name(position, value)
        return held.written_spelling.get(position, {}).get(value, value)

    def _read(self, table: str):
        """The catalog table a store table's name stands for: of a side of one, the table it holds columns of."""
        from engine.program.store import trail_of

        side = trail_of(table)
        return self.catalog.table(side[1]) if side is not None and side[1] in self.catalog.by_id else self._held(table)

    def table_names(self, table: str) -> tuple[str, ...]:
        """A stage's input as the request names it: a store table by its tab, one that merges tabs alike by each of
        them (CatalogTable.sheets), any other name as it is."""
        held = self._read(table)
        return (table,) if held is None else held.sheets

    def sheet_name(self, table: str) -> str:
        """The same as one name (CatalogTable.sheet_name)."""
        held = self._read(table)
        return table if held is None else held.sheet_name

    def line_column(self, table: str, column: str) -> bool:
        """Whether ``column`` of store table ``table`` is a line's own (its role, label, place or row id), or on a
        melted view a cell's text or its column's place: the store's, which no sheet shows."""
        from engine.program.store import ITEM, position_of

        return (self._held(table) is not None and position_of(column) is None and column in self._own(table)
                and column not in (*self.PEERS_SHOWN, ITEM))

    def reading(self, table: str, column: str) -> str | None:
        """What a cell must be for ``column`` of store table ``table`` to hold a value, where that column is a typed
        reading of a sheet's column: "a number" for its number reading, "a date" for its day and its moment. A cell that is no
        number ("n/a", "Paris") is as absent from the number reading as a blank, so a test of it is no test of
        emptiness (the Accuracy review, 2026-12-15: IsNumber(City) was labelled "City is not empty" and kept no line
        of a filled column). None for any other column: its text or fold is absent only where the cell is blank."""
        from engine.program.store import PEER_NUMBER, day_column, moment_column, number_column, peers_of, position_of

        position = position_of(column)
        if self._held(table) is None:
            return None
        if position is None:     # a melted view's cell holds a number only where the cell is one
            return "a number" if column == PEER_NUMBER and peers_of(table) else None
        return {number_column(position): "a number", day_column(position): "a date", moment_column(position): "a date"}.get(column)

    def untimed(self, table: str, column: str) -> bool:
        """Whether ``column`` of store table ``table`` is the days alone of a sheet's column that writes a time beside
        them, which its sheets show (CatalogTable.time_columns)."""
        from engine.program.store import day_column, position_of

        held, position = self._held(table), position_of(column)
        return held is not None and position is not None and column == day_column(position) and position in held.time_columns

    def timed(self, table: str, column: str) -> bool:
        """Whether ``column`` of store table ``table`` holds a date column's moments, each cell's day and the time of day
        it writes (engine/program/store.py moment_column), where every other reading of the column holds its days."""
        from engine.program.store import moment_column, position_of

        position = position_of(column)
        return self._held(table) is not None and position is not None and column == moment_column(position)

    def timed_beside(self, stored) -> dict[str, str]:
        """{a stage's column of a date column's cells -> its column of that column's moments}, of ``stored`` (a stage's
        column -> its store table and store column) where the stage holds both: the answer reads the times of day, and
        the stage's sheet shows each cell with its own."""
        from engine.program.store import position_of, text_column

        moments = {(table, position_of(column)): name for name, (table, column) in stored.items() if self.timed(table, column)}
        return {name: moments[(table, position)] for name, (table, column) in stored.items()
                if (table, position := position_of(column)) in moments and column == text_column(position)}

    def role_column(self, table: str, column: str) -> bool:
        """Whether ``column`` of store table ``table`` is a line's role (a record, a total or a heading line): the store's
        own, which a condition the person stated never names. A line's label, section or place is what a reading picks
        lines by (OnLine, InSection), the person's."""
        from engine.program.store import ROLE

        return column == ROLE and self.line_column(table, column)

    def melted(self, table: str) -> bool:
        """Whether store table ``table`` is a melted view of a catalog table (store.peers_of: its cells, its own columns or
        its blank cells, one row each; store.items_of: a list's items): a sheet of it names the upload, whose lines its
        rows are not."""
        from engine.program.store import items_of, peers_of

        return peers_of(table) is not None or items_of(table) is not None

    def items_label(self, table: str) -> str | None:
        """What a sheet of a list column's items did to the upload, its step's label ("each item of Languages a line");
        None for any other store table."""
        from engine.program.store import ITEM, items_of

        return f"each {self._own(table)[ITEM]} a line" if items_of(table) is not None and self._held(table) is not None else None

    def records_only(self, table: str) -> bool:
        """Whether every line of store table ``table`` is a record: a condition on a line's role keeps them all."""
        from engine.sheet.names import RECORD

        held = self._held(table)
        return held is not None and all(line.role == RECORD for line in held.lines)

    def lookup_label(self, table: str, columns) -> str | None:
        """The step label of a stage that joins the trail side ``table`` of a store table (store.py trail_table), its
        columns ``columns``: what it looks up and on which of the sheet's columns; None for any other table."""
        from engine.program.store import GROUPED, LOOKUP, RATES, group_grain, position_of, trail_of

        side, held = trail_of(table), self._held(table)
        if side is not None and held is not None and side[1] == GROUPED:     # "range of Age (0-18, 18-30, 30-50, 50+)"
            return ", ".join(self.column(table, column) for column in columns if group_grain(column) is not None)
        if side is None or held is None or side[1] not in (LOOKUP, RATES):
            return None
        if side[1] == RATES:
            converted = sorted({rate[0] for column in columns if (rate := self._rate(table, column)) is not None})
            if not converted:
                return None
            # each conversion on the column naming its currency: one a key reaches on the other table's, by its name,
            # its own column where it restates this table's (customers' Cur beside the orders' Currency: Catalog.restates)
            on = []
            for position in converted:
                start = self.catalog.starts.get((held.id, position))
                if start is None:
                    continue
                root = self.catalog.identities.get((held.id, position), (None,))[0]
                restated = None if root is None else self.catalog.restates(held.id, start[2], root)
                on.append(self._named(held, start[2], root, restated)[1])
            targets = sorted({self.catalog.conversions[(held.id, position)].target for position in converted})
            return f"look up the exchange rate to {', '.join(targets)} on " + ", ".join(dict.fromkeys(on))
        reached = sorted({position for column in columns if (position := position_of(column)) is not None})
        if not reached:
            return None
        sources = []
        for position in reached:
            start = self.catalog.starts.get(self.catalog.identities.get((held.id, position), (held.id, position)))
            if start is not None:
                root_id = self.catalog.identities.get((held.id, position), (held.id,))[0]
                sources.append(self.catalog.table(root_id).column_name(start[0]))
        names = [self._named(held, position)[1] for position in reached]
        return f"look up {', '.join(names)}" + (f" on {', '.join(dict.fromkeys(sources))}" if sources else "")

    def shown(self, columns) -> list[str]:
        """The columns of a stage over the store that its sheet shows, in the order the sheet shows them: each of the
        upload's own columns in the upload's order, each as the sheet writes it (its text, not its fold or its
        number), a column the request's links reach beside the column it was reached from, a converted amount's rate
        and the rate's day beside the amount and the converted amount after them; a line's own columns (its role, its
        place, its row id) are the store's and not shown (docs/SHEETS_AS_REASONING.md: the owner's "what is this
        stupid line kind and rows?", 2026-12-15). The two figures a change is computed from stand before it, as a person
        fills such a column. A column no store holds (a figure a calculation adds) follows them, as the stage has it."""
        from engine.program.store import ITEM, group_grain, items_of, key_column, peers_of, position_of, text_column

        order = {}
        tables = []
        rest = []
        texts = set()             # (table id, position) of each column shown as its text, on any side of its table
        for column in columns:
            table, _separator, name = str(column).partition("__")
            held = self._held(table)
            position = position_of(name)
            if held is not None and position is not None and name == text_column(position) and \
                    self._restated(table, held, position) is None:
                # a column a key's side restates is shown there as the other table's own column, not as itself: a
                # converted amount the other table's column equals keeps its own product column (the Accuracy review
                # of U1a.2, finding 1: one filled "Points" cell took "Amount → USD" off the calculated sheet)
                texts.add((held.id, position))
        for column in columns:
            table, _separator, name = str(column).partition("__")
            held = self._held(table)
            if held is None:
                rest.append(column)
                continue
            if held.id not in tables:
                tables.append(held.id)
            rate = self._rate(table, name)
            if rate is not None:
                order[column] = (tables.index(held.id), self._converted_at(held, rate[0]), 1, rate[0], 0 if rate[1] == "rate" else 1)
                continue
            figure = self._figure(table, name)
            if figure is not None:
                order[column] = (tables.index(held.id), figure[0], -1, 0 if figure[1] == "now" else 1)
                continue
            position = position_of(name)
            if name in self.PEERS_SHOWN and peers_of(table):
                order[column] = (tables.index(held.id), -len(self.PEERS_SHOWN) + self.PEERS_SHOWN.index(name), 0, 0, 0, 0)
                continue                                  # a melted cell: its column, then the cell, before the line's
            if name == ITEM and items_of(table) is not None:     # after the list its line's cell writes
                order[column] = (tables.index(held.id), *self._anchor(held, items_of(table)[1])[:4], 1)
                continue
            if name in self.HEADING:                      # the heading its lines stand under, before their own columns
                if name == self.HEADING[0] or f"{table}__{self.HEADING[0]}" not in columns:
                    order[column] = (tables.index(held.id), -1, 0, 0, 0, 0)
                continue
            if position is None or position >= len(held.table.columns):
                continue                                  # a line's own column
            if group_grain(name) is not None:             # after the value it is the group of
                order[column] = (tables.index(held.id), *self._anchor(held, position)[:4], 1)
                continue
            key = name == key_column(position)            # beside the column of the side's own that is it
            if name != text_column(position) and not key and (held.id, position) in texts:
                continue                                  # its text is shown (a converted amount a key reaches: on the key's side)
            restated = self._restated(table, held, position)
            if restated is not None:
                key, at = restated     # the other table's own column, after its key's columns
                order[column] = (tables.index(held.id), key, 1, len(held.table.columns) + at, 0, 0)
                continue
            side = self._side(table)
            chain = self.catalog.passes_on(held.id, position, side) if key and side is not None else None
            if chain is not None:     # the key of a table reached on through another's, before that table's columns
                order[column] = (tables.index(held.id), chain[0][1], 1, len(chain) * len(held.table.columns) + position, -1, 0)
                continue
            parent = self.catalog.parent(held.id, position) if side is not None and (held.id, position) not in self.catalog.parents else None
            # a key a column a key holds is into (the tiers' Tier, the customers' own on their side): on the tiers'
            # side, after the customers' columns, as each of the tiers' columns
            depth = len(self.catalog.hops(held.id, position)) + 1 if parent is not None and parent[0] == side and (key or not self.catalog.keys_again(held.id, position, side)) else None
            order[column] = (tables.index(held.id), *self._anchor(held, position, depth))
        return [*sorted(order, key=lambda column: order[column]), *rest]

    def _converted_at(self, held, position: int) -> int:
        """The own column a converted column's rate, its day and the converted amount follow: the later of its amount
        and the column naming its currency, so a sheet reads amount, currency, rate, day, converted amount."""
        amount, _kind, named = self.catalog.starts.get((held.id, position), (self.catalog.conversions[(held.id, position)].amount, "", None))
        return max(amount, named if named is not None and held.table.columns[named].col != -1 else amount)

    def _anchor(self, held, position: int, depth: int | None = None) -> tuple:
        """Where a column of ``held`` stands on a sheet: an own column at its place, a converted amount after its
        amount's rate, a reached column after the column it was reached from, a column a key holds after the key, those
        of a table one key further (``depth`` keys away, Catalog.hops) after those of the table nearer."""
        column = held.table.columns[position]
        if column.col != -1:
            return (position, 0, 0, 0, 0)
        if (held.id, position) in self.catalog.conversions:
            return (self._converted_at(held, position), 2, position, 0, 0)
        start = self.catalog.starts.get((held.id, position))
        if start is not None:
            return (*self._anchor(held, start[0])[:1], 1, position, 0, 0)
        hops = self.catalog.hops(held.id, position)
        if hops:        # after the key it is held through (Catalog.hops: the first, a key of this table's own)
            depth = depth or len(hops)
            if depth == 1:
                return (hops[0][1], 1, position, 0, 0)
            # a side's columns stand together, its key first: the tiers' and the regions' columns, both two keys away,
            # stood interleaved by their places (the Accuracy review's K2, 2026-12-16)
            chain = (*hops, self.catalog.owner(held.id, position)) if depth > len(hops) else hops
            return (hops[0][1], 1, depth * len(held.table.columns) + self._chain_key(held, chain, position), position, 0)
        return (len(held.table.columns) + position, 0, 0, 0, 0)

    def _chain_key(self, held, chain: tuple, default: int) -> int:
        """The position of ``held``'s key whose chain of keys (its hops and itself, and those it passes on through:
        Catalog.passes_on) is ``chain``, else ``default``."""
        into = self.catalog.parents[chain[-1]][0] if chain[-1] in self.catalog.parents else None
        for key in range(len(held.table.columns)):
            if self.catalog.owner(held.id, key) in self.catalog.parents and (*self.catalog.hops(held.id, key), self.catalog.owner(held.id, key)) == chain or into is not None and self.catalog.passes_on(held.id, key, into) == chain:
                return key
        return default


def read_as_of(candidate):
    """The own-data path's plain reading of ``candidate`` (engine/program/output.py read_as), its first evidence, or
    None."""
    evidence = getattr(candidate, "evidence", None) or ()
    first = evidence[0] if evidence else None
    return first if isinstance(first, str) and first else None


UNANSWERABLE = "The sheet does not hold what this question asks."
RETRY_FAILED = "The retry could not write a query that runs on this sheet."
RETRY_EMPTY = "The retry's query found no value on this sheet."


def _rounded(value):
    return None if value is None else round(float(value), 4)


# The four marks an answer carries, each a level of the fitted formula's probability that it is right
# (engine/program/mark.py, under its three cuts): the icon a client shows with the answer, at once (owner, 2026-11-27).
VERY_LIKELY_CORRECT, LIKELY_CORRECT, LIKELY_WRONG, VERY_LIKELY_WRONG = (
    "very_likely_correct", "likely_correct", "likely_wrong", "very_likely_wrong")


def level_of(selection):
    """The level of a selection's mark, one of the four: very likely wrong where the path decided on no answer (its
    likeliest is served and owed the retry), likely wrong where the answer is warned, very likely correct where the
    mark reaches its formula's cut ``sure``, else likely correct. Serving's ``check`` and the evaluators' records read
    it here."""
    if selection.selected is None:
        return VERY_LIKELY_WRONG
    if selection.warned:
        return LIKELY_WRONG
    return VERY_LIKELY_CORRECT if selection.sure else LIKELY_CORRECT


def answer_check(selection, candidate):
    """The response's ``check`` of a decided answer, complete when the answer is: its ``level`` (very likely correct
    from the mark formula's cut ``sure``, likely correct, or likely wrong: ``PoolSelection.warned``, below its cut
    ``flag`` or another answer's reading reads word for word like it), the mark's probability, and the reason the
    mark opens on: how the question was read and how sure the choice was, and for a likely-wrong answer what else the
    question may mean (the runner-up's reading) with the coordinates it reads differently
    (engine/program/language.coordinates). No other model is asked: nothing here is pending."""
    from engine.answer_presentation import answered_reason, warned_reason
    read, confidence = read_as_of(candidate), selection.confidence
    if not selection.warned:
        return {"state": "answered", "level": level_of(selection), "confidence": _rounded(confidence),
                "reason": answered_reason(read, confidence)}
    other = selection.runner_up
    also = read_as_of(selection.pool[other]) if other is not None else None
    return {"state": "warned", "level": level_of(selection), "confidence": _rounded(confidence),
            "reason": warned_reason(read, also, confidence, selection.alike, selection.unheld),
            "coordinates": list(selection.uncertain), "also_read_as": also}


def owes_retry(response) -> bool:
    """Whether ``response`` (a ``serve`` answer) is owed the retry: it was served very likely wrong."""
    check = response.get("check") if isinstance(response, dict) else None
    return isinstance(check, dict) and check.get("level") == VERY_LIKELY_WRONG and check.get("state") == "erred" \
        and "retry" not in check


def erred_reason(read_as, confidence, unheld=""):
    from engine.answer_presentation import erred_reason as reason
    return reason(read_as, confidence, unheld)


def retried_model():
    from engine import config
    return f"{config.QUERY_MODEL} (retry: a written SQLite query)"


def retried_result(retried):
    """A retry's rows as the response's result."""
    return {"columns": list(retried.columns), "rows": [["" if value is None else value for value in row] for row in retried.rows]}


def retried_unit(retried, tables):
    """How a reply writes each column of a retry's rows (the response's ``unit``, engine/answer_presentation.py), or None: one
    its query worked out, which holds a fraction no cell of ``tables``, the workbook it read, holds, as a figure told alone is,
    or with the decimals the query rounds it to; the sheet's own numbers as they stand, and whole ones too, which may say
    years or codes. Every question whose retry gives a list was told its cells: what is left of each budget was "390.502025697"
    (2026-12-29)."""
    fractions = [{row[at] for row in retried.rows if isinstance(row[at], float)} for at in range(len(retried.columns))]
    if not any(fractions):
        return None
    from engine.program.language import STATED_PLACES_MOST
    from engine.retry import shown

    held = {shown(cell) for table in tables for row in table["rows"] for cell in row if isinstance(cell, float)}
    rounds = re.search(r"(?i)\bround\s*\(", bare_sql(retried.sql) or "") is not None
    units = [None if not told - held else
             "rounded" if rounds and all(len(str(value).partition(".")[2]) <= STATED_PLACES_MOST for value in told) else "figure" for told in fractions]
    return units if any(units) else None


def retried_check(retried):
    """The ``check`` of an answer the retry wrote (engine/retry.py): likely correct (the choice gave it no
    probability: on the answers it rewrote, the retry was right on 61 of 95 and 37 of 56, spider/results/RESULTS.md
    2026-11-27), its reason, and the retry's own record."""
    from engine.answer_presentation import retried_reason
    return {"state": "retried", "level": LIKELY_CORRECT, "confidence": None,
            "reason": retried_reason(retried.reason), "retry": retried.record()}
