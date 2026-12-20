"""retry.py — the own-data retry: Gemini 4 Neon writes one query when the Decisions path's answer is very likely wrong,
or when the person retries an answer.

Owner's decision, 2026-11-21: the path never asks back for its own uncertainty ("you can't push your failure to
users"). Every answer is served and marked (engine/program/closed.py: answered, warned, erred); an erred answer is
retried here at once, and the person may retry any marked answer. A retry reads the workbook the Decisions path reads
(``workbook_tables`` of engine/tables.py TableQuery.workbook's catalog: each compiled table of a tab, its record lines,
with the columns the request's links add to it, "bank → country", "country → continent", "amount → USD"). It describes
those tables (each table's columns with their types, its row count, its first lines and, for a text column of few
values, those values), sends
the question with it through engine/llm.py ``write_query`` (one call), guards the query the model writes (one SELECT,
no forbidden keyword: engine/tables.py ``TableQuery.guard``) and runs it on the request's database (engine/prepared.py)
over typed copies of the request's tables: TEMP tables built from their rows, each named as its table, numbers as
numbers and text as text by the column's own cells (a column whose every filled cell is a plain number, none
zero-padded, is numbers), read-only, bounded in time and rows; the database's own tables are not touched. A query that fails is sent back with its
error once. The model may say the tables cannot answer the question: that is the one case the person is asked (the
question is wrong). The query, its reason and the model are recorded on the answer. Nothing here logs a question, a
cell or a query.
"""
from __future__ import annotations

import math
import re
import sqlite3
import time
from dataclasses import dataclass
from decimal import Decimal

from engine import config
from engine.llm import LLMUnavailable, write_query
from engine.request_timing import span

SAMPLE_ROWS = 5               # a table's first lines shown to the model
FEW_VALUES = 25               # a text column of at most this many distinct values lists them all
VALUE_CHARS = 60              # a shown cell is cut to this many characters
ROW_LIMIT = 10_000            # rows a retried answer returns at most
QUERY_SECONDS = 15.0          # a written query runs this long at most
REPAIRS = 1                   # a failed query is sent back with its error this many times

# Where the answer stands in the rows the query returns. The public benchmark told the models it compares this so and
# the retry was not told: its right values then stood behind a label column (9 of the 71 DataBench test answers it
# rewrote at release 4a3b86e5, 2 of 102 on WikiTableQuestions).
ANSWER_FIRST = ("Put the answer itself in the first output column: one row holding the value for a single answer, one row "
                "per item for a list; supporting columns may follow it.")
SYSTEM = (
    "You answer a person's question about their spreadsheet by writing ONE SQLite SELECT statement over the tables "
    "described. A column named \"a → b\" holds what the sheet's column a reaches (a bank's country, a country's "
    "continent, an amount in another currency): use it as any column. "
    "The tables are the tabs of one workbook, in its order: answer from ONE tab, the tab in view when one "
    "is named, else the first tab that holds what the question asks, and combine tabs only when the question asks "
    "across them. Use only those tables and columns, each name in double quotes exactly as given. Numbers are stored as "
    "numbers and dates as ISO text (YYYY-MM-DD). Do not use WITH clauses or the REPLACE function; use subqueries. "
    "Name each output column for what it holds. Read the question literally: a total is a SUM, a count of lines a "
    "COUNT, and a filter matches the values the tables actually hold (match text case-insensitively when the "
    "question's spelling differs). If the tables do not hold what the question asks, set answerable to false, leave "
    "sql empty, and say in one sentence, in the person's terms, what is missing. The reason is one plain sentence "
    "saying how the query reads the question. " + ANSWER_FIRST
)


@dataclass(frozen=True)
class Retried:
    """A retry's outcome: the model's query and reason; the rows it returned (columns, rows) when it ran; answerable
    False when the model says the tables cannot answer the question; error when the query could not run (guarded out
    or failed, after its one repair) or the call failed."""
    answerable: bool
    sql: str
    reason: str
    columns: tuple[str, ...] = ()
    rows: tuple[tuple, ...] = ()
    error: str | None = None

    @property
    def answered(self) -> bool:
        return self.answerable and self.error is None

    @property
    def empty(self) -> bool:
        """The query ran and found no value: no row, or rows whose every cell is blank (a total over no line). That is
        not an answer: served as one, its reply was a question back under the mark of a likely-correct answer."""
        return self.answered and not any(value is not None and str(value).strip() for row in self.rows for value in row)

    def record(self) -> dict:
        return {"model": config.QUERY_MODEL, "sql": self.sql or None, "reason": self.reason,
                "answerable": self.answerable, "error": self.error}


def workbook_tables(catalog) -> list[dict]:
    """The retry's tables of a workbook's catalog (engine/program/catalog.py; connected, engine/program/connected.py, in a
    served request): one per compiled table of a tab, named by its tab (a tab's second table "<tab> (2)"), its columns by
    the catalog's names (the sheet's headers, a repeated one by its letter, a link's column by its path), its record
    lines (no title, header or printed total) with each cell as a number, an ISO day or the text the sheet wrote."""
    from engine.program.catalog import KIND_TABLE
    from engine.sheet.names import V_DATE, V_NUMBER

    out, seen_tabs = [], {}
    for table in catalog.tables:
        if table.kind != KIND_TABLE:
            continue
        count = seen_tabs.get(table.tab, 0) + 1
        seen_tabs[table.tab] = count
        columns, names = [], set()
        for position in range(len(table.table.columns)):
            name, at = str(table.column_name(position)), 2
            while name in names:
                name, at = f"{table.column_name(position)} ({at})", at + 1
            names.add(name)
            columns.append(name)
        kinds = [column.kind for column in table.table.columns]
        rows = [[table.numbers[p][i] if kinds[p] == V_NUMBER else
                 (table.days[p][i] or table.written[p][i]) if kinds[p] == V_DATE else table.written[p][i]
                 for p in range(len(columns))]
                for i, data in enumerate(table.is_data) if data]
        out.append({"name": table.tab if count == 1 else f"{table.tab} ({count})", "columns": columns, "rows": rows})
    return out


KEEP_FIRST = "The retry left out source data used in the original calculation. Kept the first answer."


@dataclass(frozen=True)
class SourceRequirements:
    table: int
    columns: frozenset[int]
    original: tuple
    missing_printed_rows: bool = False


def source_requirements(catalog, program, rows, trace):
    """Compare only an executed, supported first reading of a single physical
    table. Family, hidden, section and joined fields need no guessing."""
    from engine.program.catalog import KIND_TABLE
    from engine.program.language import Agg, Check, Rank, columns_of, tables_of
    if not (trace or {}).get("source_constraint") or not rows or not isinstance(program, (Agg, Check, Rank)):
        return None
    ids = tables_of(program)
    if len(ids) != 1:
        return None
    physical = [t for t in catalog.tables if t.kind == KIND_TABLE]
    source = next((i for i, t in enumerate(physical) if t.id in ids), None)
    if source is None or physical[source].knowledgebase:
        return None
    columns = frozenset(c.position for c in columns_of(program))
    if not columns or min(columns) < 0 or max(columns) >= len(physical[source].table.columns):
        return None
    missing = False
    if trace["source_constraint"] == "group_total" and isinstance(program, Rank):
        # The retry's copy includes data rows only. A reconciled rank can
        # explicitly need printed peer rows that this copy cannot read.
        table = physical[source]
        mask = table.all_mask & ~table.data_mask
        for atom in program.where:
            mask &= table.condition_mask(atom)
        missing = bool(mask)
    return SourceRequirements(source, columns, tuple(tuple(r) for r in rows), missing)


def _omitted_source(requirements, tables, copies, reads, rows):
    """Only reject a different result reading the same table without required
    rows or columns. SQLite reports actual bound identifiers even through an alias.
    Other sources, split tables and constant-only reads are inconclusive."""
    if not requirements or not rows or len(copies) != len(tables):
        return False
    if not any(v is not None and str(v).strip() for r in rows for v in r):
        return False
    if any(len(r) == 0 for r in rows) or any(len(r) == 0 for r in requirements.original):
        return False
    def same(a, b):
        if str(a) == str(b):
            return True
        if isinstance(a, (int, float)) and not isinstance(a, bool):
            try:
                return Decimal(str(a)) == Decimal(str(b))
            except ArithmeticError:
                return False
        return False
    if len(rows) == len(requirements.original) and all(same(a[0], b[0]) for a, b in zip(rows, requirements.original)):
        return False
    table = requirements.table
    columns = tables[table]["columns"]
    if len(set(c.casefold() for c in columns)) != len(columns):
        return False
    # SQLite reports an empty column name for COUNT(*) without a predicate.
    # It still read the table. Include such reads on other tables as well.
    if {t for t, c in reads if t} != {copies[table][0]}:
        return False
    used = {c.casefold() for t, c in reads if c and t == copies[table][0]}
    return requirements.missing_printed_rows or any(columns[p].casefold() not in used for p in requirements.columns)


def retry(question: str, tables: list[dict], guard, *, requirements=None) -> Retried:
    """The retry of ``question`` over the request's ``tables`` (normalized: name, columns, rows), on the request's
    database. ``guard`` is the one SQL guard (engine/tables.py TableQuery.guard). Never raises: a failed call is a
    Retried with its error."""
    from engine.prepared import scratch_database

    with span("retry"), scratch_database() as database:
        connection = database.connection
        copies = []
        try:
            try:
                _typed_copies(connection, tables, copies)
            except (sqlite3.Error, OverflowError, ValueError) as exc:
                return Retried(True, "", "", error=f"copies: {type(exc).__name__}: {exc}")
            prompt = _prompt(question, connection, copies, database.active_sheet)
            try:
                written = write_query(SYSTEM, prompt)
            except LLMUnavailable as exc:
                return Retried(True, "", "", error=str(exc))
            for attempt in range(REPAIRS + 1):
                if not written.answerable:
                    return Retried(False, "", written.reason)
                ok, why = guard(written.sql)
                error = None if ok else f"guard: {why}"
                if ok:
                    try:
                        reads = set()
                        if requirements:
                            def observe(action, table, column, db, owner):
                                if action == sqlite3.SQLITE_READ:
                                    reads.add((table, column))
                                return sqlite3.SQLITE_OK
                            connection.set_authorizer(observe)
                        try:
                            columns, rows = _run(connection, written.sql)
                        finally:
                            if requirements:
                                connection.set_authorizer(None)
                        if _omitted_source(requirements, tables, copies, reads, rows):
                            return Retried(True, written.sql, written.reason, error=KEEP_FIRST)
                        return Retried(True, written.sql, written.reason, columns, rows)
                    except sqlite3.Error as exc:
                        error = f"{type(exc).__name__}: {exc}"
                if attempt == REPAIRS:
                    return Retried(True, written.sql, written.reason, error=error)
                try:
                    written = write_query(SYSTEM, f"{prompt}\n\nYOUR QUERY:\n{written.sql}\n\nIT FAILED: {error}\n"
                                                  "Write it again, following the rules.")
                except LLMUnavailable as exc:
                    return Retried(True, written.sql, written.reason, error=str(exc))
            return Retried(True, written.sql, written.reason, error="no query ran")
        finally:
            for name, _continues in copies:
                connection.execute(f"DROP TABLE IF EXISTS temp.{_q(name)}")


def _q(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][-+]?\d+)?")


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


INTEGER_RANGE = (-(2 ** 63), 2 ** 63 - 1)     # SQLite's INTEGER: a whole number past it stays text, as written


def _kind(values) -> str:
    """INTEGER or REAL when every filled cell is a plain number (none zero-padded, so a code such as "007" stays text)
    and one is filled; TEXT otherwise, and for a column of whole numbers one of which SQLite's INTEGER cannot hold."""
    kind, seen = "INTEGER", False
    for value in values:
        if _blank(value):
            continue
        if isinstance(value, bool) or not (isinstance(value, (int, float, Decimal)) or _NUMBER.fullmatch(str(value).strip())):
            return "TEXT"
        seen = True
        if isinstance(value, (int, str)) and not (isinstance(value, str) and ("." in value or "e" in value.lower())):
            if not INTEGER_RANGE[0] <= int(str(value).strip()) <= INTEGER_RANGE[1]:
                return "TEXT"
        if isinstance(value, str) and ("." in value or "e" in value.lower()):
            kind = "REAL"
        elif not isinstance(value, (int, str)) and not float(value).is_integer():
            kind = "REAL"
        elif isinstance(value, (float, Decimal)):
            kind = "REAL"
    return kind if seen else "TEXT"


def _cell(value, kind: str):
    if _blank(value):
        return None
    if kind == "INTEGER":
        return int(str(value).strip())       # an int or a whole number's digits (_kind): exact, never through a float
    if kind == "REAL":
        return float(value)
    return str(value)


PART_LINE = "_line"     # the line's number in each part of a table split across copies (_parts)


def _parts(name: str, columns: list[str], widest: int, taken: set[str]) -> list[tuple[str, str | None, list[int]]]:
    """A table's copies: (name, the table it continues or None, its columns' positions). A table of at most ``widest``
    columns, SQLite's most, is one copy as it is. A wider one (a table the request's links connect can reach more:
    four keys into a table of 119 columns reached 488) is split into copies of at most ``widest`` columns, each with the
    line's number first (PART_LINE) so the query joins them line for line; a copy after the first is
    "<table> (columns N)", told apart (``_apart``) from every name ``taken``: the request's own tables' names are
    taken before any copy is named, so a tab named "Sales (columns 2)" keeps its name and Sales' columns."""
    if len(columns) <= widest:
        return [(name, None, list(range(len(columns))))]
    size = widest - 1
    return [(name if at == 0 else _apart(f"{name} (columns {at // size + 1})", taken), None if at == 0 else name,
             list(range(at, min(at + size, len(columns))))) for at in range(0, len(columns), size)]


def _apart(name: str, taken: set[str]) -> str:
    """``name``, or "<name> (2)", "(3)" ... when SQLite would read it as one already ``taken``: its names of tables and
    of a table's columns ignore case ("Total" and "TOTAL" are one column), so they are told apart by their casefold."""
    held, at = name, 2
    while held.casefold() in taken:
        held, at = f"{name} ({at})", at + 1
    taken.add(held.casefold())
    return held


def _typed_copies(connection, tables: list[dict], copies: list[tuple[str, str | None]]) -> list[tuple[str, str | None]]:
    """TEMP tables of the request's tables, each named as its table so the written query's unqualified names read it,
    each column typed by its cells (``_kind``); a table wider than SQLite holds in several copies (``_parts``); two
    tables or two columns of a table whose names differ only by case told apart (``_apart``). Adds each copy's name
    and the table it continues (None for a table's first) to ``copies`` as it is made, so the caller drops every copy
    made even when a later one fails. Every name is new to the request's database: the tables' own names are taken
    first, every copy's name told apart from them and from each other, so no copy replaces another or a table the
    database already holds; a copy is listed before its lines are written, so one whose writing fails is dropped too."""
    widest = connection.getlimit(sqlite3.SQLITE_LIMIT_COLUMN)
    taken = {str(row[0]).casefold() for row in connection.execute("SELECT name FROM temp.sqlite_master WHERE type = 'table'")}
    named = [_apart(str(table["name"]), taken) for table in tables]
    for table, name in zip(tables, named):
        rows = table["rows"]
        held = {PART_LINE.casefold()} if len(table["columns"]) > widest else set()
        columns = [_apart(str(column), held) for column in table["columns"]]
        kinds = [_kind(row[at] if at < len(row) else None for row in rows) for at in range(len(columns))]
        parts = _parts(name, columns, widest, taken)
        for part, continues, positions in parts:
            names, types = [columns[at] for at in positions], [kinds[at] for at in positions]
            line = len(parts) > 1
            if line:
                names, types = [PART_LINE, *names], ["INTEGER", *types]
            connection.execute(f"CREATE TEMP TABLE {_q(part)} (" + ", ".join(f"{_q(column)} {kind}" for column, kind in zip(names, types)) + ")")
            copies.append((part, continues))
            connection.executemany(f"INSERT INTO temp.{_q(part)} VALUES ({','.join('?' * len(names))})",
                                   ([*([number] if line else []), *(_cell(row[at] if at < len(row) else None, kinds[at]) for at in positions)]
                                    for number, row in enumerate(rows)))
    return copies


def _shown(value) -> str:
    if value is None:
        return "NULL"
    text = repr(value) if not isinstance(value, str) else repr(value[:VALUE_CHARS])
    return text


def _prompt(question: str, connection, copies: list[tuple[str, str | None]], in_view: str | None = None) -> str:
    """The question and its tables as the model reads them: per table its columns with their SQLite types, its row
    count, its first SAMPLE_ROWS lines, and the values of each text column that holds at most FEW_VALUES of them; the
    tab the client has in view (engine/prepared.py RequestDatabase.active_sheet) when the workbook has several. A
    copy that continues a table split across copies (``_parts``) says so, and how to join it."""
    parts = []
    for name, continues in copies:
        info = connection.execute(f"PRAGMA temp.table_info({_q(name)})").fetchall()
        columns = [(row[1], row[2] or "TEXT") for row in info]
        count = connection.execute(f"SELECT COUNT(*) FROM temp.{_q(name)}").fetchone()[0]
        split = any(other == name for _part, other in copies)
        joined = (f"; more of the columns of {_q(continues)}, line for line: join the two on {_q(PART_LINE)}" if continues is not None else
                  f"; its other columns are in the tables that continue it, joined on {_q(PART_LINE)}" if split else "")
        lines = [f"TABLE {_q(name)} ({count} rows{joined})"]
        for column, kind in columns:
            line = f"  {_q(column)} {kind}"
            if kind.upper() not in ("REAL", "INTEGER", "NUM", "NUMERIC"):
                distinct = connection.execute(
                    f"SELECT DISTINCT {_q(column)} FROM temp.{_q(name)} WHERE {_q(column)} IS NOT NULL LIMIT {FEW_VALUES + 1}").fetchall()
                if 0 < len(distinct) <= FEW_VALUES:
                    line += " values: " + ", ".join(_shown(row[0]) for row in distinct)
            lines.append(line)
        sample = connection.execute(f"SELECT * FROM temp.{_q(name)} LIMIT {SAMPLE_ROWS}").fetchall()
        if sample:
            lines.append("  first rows:")
            lines.extend("    (" + ", ".join(_shown(value) for value in row) + ")" for row in sample)
        parts.append("\n".join(lines))
    tabs = [name for name, continues in copies if continues is None]
    view = f"\n\nTAB IN VIEW: {_q(in_view)}" if in_view and len(tabs) > 1 and in_view in tabs else ""
    return "TABLES:\n" + "\n\n".join(parts) + view + f"\n\nQUESTION: {question}"


def _run(connection, sql: str) -> tuple[tuple[str, ...], tuple[tuple, ...]]:
    """The written query's columns and rows (at most ROW_LIMIT), run read-only and stopped after QUERY_SECONDS."""
    from engine.prepared import arm_deadline
    from engine.request_deadline import expired

    deadline = time.monotonic() + QUERY_SECONDS
    connection.set_progress_handler(lambda: 1 if time.monotonic() > deadline or expired() else 0, 10_000)
    connection.execute("PRAGMA query_only = ON")
    try:
        cursor = connection.execute(sql)
        rows = cursor.fetchmany(ROW_LIMIT)
        columns = tuple(str(d[0]) for d in cursor.description or ())
    finally:
        connection.execute("PRAGMA query_only = OFF")
        arm_deadline(connection)             # the request's own deadline again: a connection holds one handler
    return columns, tuple(tuple(_value(value) for value in row) for row in rows)


def _value(value):
    """A cell as the answer shows it: a float printed to its 12 significant digits (a sum of money read as floats is
    not 0.30000000000000004), a whole float as an integer."""
    if isinstance(value, float) and math.isfinite(value):
        rounded = float(f"{value:.12g}")
        return int(rounded) if rounded.is_integer() and abs(rounded) < 1e15 else rounded
    return value


__all__ = ["KEEP_FIRST", "source_requirements", "ANSWER_FIRST", "Retried", "retry", "SYSTEM", "workbook_tables"]
