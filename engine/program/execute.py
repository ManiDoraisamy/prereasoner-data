"""Running a program on the request's tables: through the typed AST for the candidates the verifier reads, and through the dual deterministic emitters, both programs checked against each other, for a chosen one."""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from engine.deterministic import DeterministicAnalysis, ExecutionMode
from engine.numeric import DecimalText
from engine.prepared import SharedConnection
from engine.program.catalog import CatalogTable
from engine.program.language import Agg, Breakdown, Calc, Check, Col, Groups, Program, Rank, Show, Stated, tables_of
from engine.program.lowering import to_plan, to_query
from engine.program.names import ENTITY_GROUP, ENTITY_LINE, ENTITY_PEER, GRAIN_CALENDAR_MONTH, GRAIN_WEEKDAY, MAX, MIN
from engine.program.names import COLUMN_COUNT
from engine.program.store import RequestTables
from engine.sheet.values import parse_period
from engine.sql_ast import render_query, weekday_name

# The candidates run on SQLite's own floats: fifty of them on a large table cost what one costs in exact decimals. Their answers are compared with printed figures at 1e-6 and differ from exact arithmetic at about 1e-13. A chosen program's answer comes from run_dual, in exact decimals.
SQL_DIALECT = "standard"


@dataclass(frozen=True, slots=True)
class Result:
    """A program's answer: rows of cells as the sheet wrote them, its own spelling restored where the program keyed by the fold."""
    rows: tuple[tuple, ...]


def needs_peers(program: Program) -> tuple[str, ...]:
    """The tables whose melted view a program reads: a rank across peer columns, a figure of them cell by cell."""
    if isinstance(program, Stated):
        return needs_peers(program.figure)
    if isinstance(program, Calc):
        return needs_peers(program.left) + needs_peers(program.right)
    if isinstance(program, Agg):
        return (program.table,) if program.cells else ()
    if isinstance(program, Rank) and program.blanks:     # its own columns' blank cells, which no melted view of filled cells holds
        return ()
    return (program.table,) if isinstance(program, Rank) and program.entity == ENTITY_PEER else ()


def needs_items(program: Program) -> tuple[str, ...]:
    """The tables whose list items a program reads (items_table): a rank of a list's items, a count of them apart."""
    if isinstance(program, Stated):
        return needs_items(program.figure)
    if isinstance(program, (Calc, Check)):
        return tuple(table for side in (program.left, program.right) if isinstance(side, (Agg, Rank, Calc, Check, Stated)) for table in needs_items(side))
    return (program.table,) if isinstance(program, (Agg, Rank)) and program.items else ()


def needs_bands(program: Program) -> tuple[tuple, ...]:
    """The stated ranges a program reads (bands_table): each (table, position of the number key, ranges)."""
    if isinstance(program, Stated):
        return needs_bands(program.figure)
    if isinstance(program, (Calc, Check)):
        return tuple(held for side in (program.left, program.right) if isinstance(side, (Agg, Rank, Calc, Check, Stated)) for held in needs_bands(side))
    return ((program.table, program.key.position, program.bands),) if isinstance(program, Rank) and program.bands else ()


def needs_columns(program: Program) -> tuple[str, ...]:
    """The tables whose own columns a program counts (store.columns_table): the number of the sheet's columns, which no
    stated figure restates (language.Stated)."""
    if isinstance(program, (Calc, Check)):
        return tuple(table for side in (program.left, program.right) if isinstance(side, (Agg, Rank, Calc, Check, Stated)) for table in needs_columns(side))
    return (program.table,) if isinstance(program, Agg) and program.function == COLUMN_COUNT else ()


def needs_blanks(program: Program) -> tuple[str, ...]:
    """The tables whose own columns' blank cells a program counts (store.blanks_table): its columns ranked by them."""
    if isinstance(program, (Calc, Check)):
        return tuple(table for side in (program.left, program.right) if isinstance(side, (Agg, Rank, Calc, Check, Stated)) for table in needs_blanks(side))
    return (program.table,) if isinstance(program, Rank) and program.blanks else ()


def prepare(program: Program, tables: RequestTables):
    """Load what a program reads, and return its query (to_query): each table it reads, with the stored columns its
    query reads (engine/program/store.py stores a position once read), and a peer rank's melted view."""
    query = to_query(program, tables.catalog)
    for table_id in tables_of(program):
        tables.ensure(table_id)
    tables.ensure_query(query)
    for table_id in needs_peers(program):
        tables.ensure_peers(table_id)
    for table_id in needs_items(program):
        tables.ensure_items(table_id)
    for table_id, position, bands in needs_bands(program):
        tables.ensure_bands(table_id, position, bands)
    for table_id in needs_columns(program):
        tables.ensure_columns(table_id)
    for table_id in needs_blanks(program):
        tables.ensure_blanks(table_id)
    return query


_LETTERS = re.compile(r"[^\W\d_]+")     # a run of letters of any script


def month_words(table: CatalogTable, position: int) -> dict[int, str]:
    """Each month of any year a date column holds, as its cells write it: the one run of letters that every cell of that
    month holds and no cell of another month does ("October" in "October 5, 1978" and "Sun, October 12, 1978"; "Sept"
    in "Sept. 28"). A month whose cells share no such run, or more than one, is not named: written in digits alone, or
    a lone cell whose weekday is in no other month's cells."""
    every: dict[int, set[str]] = {}     # the runs each of the month's cells holds
    some: dict[int, set[str]] = {}      # the runs any of its cells holds
    for line, day in zip(table.lines, table.days[position]):
        cell = line.cells.get(position)
        if cell is None or not isinstance(cell.raw, str) or not day or len(day) < 7:     # the text as written, a typed day's too
            continue
        month, runs = int(day[5:7]), set(_LETTERS.findall(cell.raw))
        every[month] = every[month] & runs if month in every else runs
        some[month] = some.get(month, set()) | runs
    named = {}
    for month, runs in every.items():
        alone = runs.difference(*(held for at, held in some.items() if at != month))
        if len(alone) == 1:
            named[month] = alone.pop()
    return named


def _displayed(program: Program, rows, tables: RequestTables) -> tuple[tuple, ...]:
    """Rows with the sheet's spelling back, and no row at all for a result that says nothing: a sum over no lines is one row of NULL."""
    if isinstance(program, Rank) and program.place is not None:
        # the place the named line or group holds: no line or group counted says it is not among those ranked, and has none
        rows = [tuple(row) for row in rows]
        return tuple(rows) if rows and rows[0][0] is not None and float(rows[0][0]) > 0 else ()
    if isinstance(program, Rank) and program.entity == ENTITY_LINE and program.count == 1 and program.nth == 1:
        rows = [tuple(row[1:]) for row in rows]      # the line number that put tied lines in sheet order (lowering.TIED_LINE)
    if not rows or all(all(cell is None for cell in row) for row in rows):
        return ()
    if isinstance(program, Groups):          # how many groups are kept, or their keys in the sheet's spelling
        if not program.listing:
            return tuple(tuple(row) for row in rows)
        words = tables.catalog.table(program.table).written_spelling[program.key.position]
        return tuple((words.get(row[0], row[0]),) for row in rows)
    if isinstance(program, Check) and program.said is not None:     # the question's word that holds; equal says neither
        verdict = float(rows[0][0])
        return ((program.said[0],),) if verdict > 0 else ((program.said[1],),) if verdict < 0 else ()
    if isinstance(program, Check):          # a verdict, 1 or 0 from either program, reads as the yes or no it is
        return (("True" if rows[0][0] else "False",),)
    if isinstance(program, Breakdown):      # each group's cells by their fold, back in the sheet's spelling
        spellings = [tables.catalog.table(column.table).written_spelling[column.position] for column in program.groups]
        width = len(spellings)
        if program.grain == GRAIN_WEEKDAY:      # the first key's day of the week, by its name
            rows = [(weekday_name(row[0]), *row[1:]) for row in rows]
        return tuple(tuple(words.get(cell, cell) for words, cell in zip(spellings, row[:width])) + tuple(row[width:]) for row in rows)
    if isinstance(program, Rank) and program.grain == GRAIN_WEEKDAY:
        return tuple((weekday_name(row[0]), *row[1:]) for row in rows)
    if isinstance(program, Rank) and program.grain == GRAIN_CALENDAR_MONTH:     # the month as the column writes it
        words = month_words(tables.catalog.table(program.key.table), program.key.position)
        return tuple((words.get(int(row[0]), row[0]) if row[0] is not None else None, *row[1:]) for row in rows)
    keyed: Col | None = None
    if isinstance(program, Rank) and program.also is not None:     # a pair of keys: each cell back in its column's spelling
        spellings = [tables.catalog.table(column.table).written_spelling[column.position] for column in (program.key, program.also)]
        return tuple(tuple(words.get(cell, cell) for words, cell in zip(spellings, row[:2])) + tuple(row[2:]) for row in rows)
    if isinstance(program, Show) and program.every:     # the lines' own text, as stored
        return tuple(tuple(row) for row in rows)
    if isinstance(program, Show) and program.listing and len(program.shown) > 1:     # each column's folds back in its spelling
        spellings = [tables.catalog.table(column.table).written_spelling[column.position] for column in program.shown]
        return tuple(tuple(words.get(cell, cell) for words, cell in zip(spellings, row)) for row in rows)
    if isinstance(program, Show) and program.listing:
        keyed = program.shown[0]
    elif isinstance(program, Rank) and program.entity == ENTITY_GROUP and program.grain is None and not program.items and not program.bands:     # a month or year, an item, a stated range, is its own text
        keyed = program.key
    if keyed is None:
        return tuple(tuple(row) for row in rows)
    words = tables.catalog.table(keyed.table).written_spelling[keyed.position]
    return tuple((words.get(row[0], row[0]), *row[1:]) for row in rows)


def run(program: Program, tables: RequestTables) -> Result:
    """The program through the typed AST, on SQLite's floats."""
    query = prepare(program, tables)
    return Result(_displayed(program, tables.execute(render_query(query, dialect=SQL_DIALECT)), tables))


def _plain(cell):
    """A cell as an answer prints it: an exact number as its canonical decimal text (engine/numeric.py), so the SQL and
    the Python program print the same number alike ("6431836", never "6431836.0" from one of them), text that keeps the
    number for the wire (DecimalText); a day as ISO text."""
    if isinstance(cell, Decimal):
        return DecimalText(cell)
    return cell.isoformat() if hasattr(cell, "isoformat") else str(cell) if cell is not None and not isinstance(cell, (str, int, float)) else cell


def displayed(program: Program, rows, tables: RequestTables) -> tuple[tuple, ...]:
    """The rows a deterministic run of the program returned (each a sequence of cells), as the program shows them: exact
    numbers as their canonical decimal text, days as ISO text, and the sheet's own spelling restored (_displayed)."""
    return _displayed(program, [tuple(_plain(cell) for cell in row) for row in rows], tables)


def period_apart(table: CatalogTable, positions) -> dict[str, str]:
    """{a compared column's name -> the period that tells it apart}: the words of its name that no other compared
    column's name shares with all, where they are a period written in digits. "2023 Production" among "2024
    Production" and "Percent Change Production" is 2023, the year "which year saw the greater production" asks for;
    "Percent Change Production" keeps its name. Columns that share no word, or whose own words are no period, keep
    their names: a month in words is a language's, and no rule of this file reads one."""
    columns = [table.columns[position] for position in positions if position < len(table.columns)]
    words = [column.name.split() for column in columns]
    if len(words) < 2:
        return {}
    shared = set(words[0]).intersection(*words[1:])
    if not shared:
        return {}
    own = {column.name: " ".join(word for word in held if word not in shared) for column, held in zip(columns, words)}
    return {name: text for name, text in own.items() if text and parse_period(text) is not None and list(own.values()).count(text) == 1}


def told_apart(table: CatalogTable, positions) -> dict[str, str]:
    """{a compared column's name -> what tells it apart from the others compared}: its own cell of the header where
    one level of the headers alone tells the columns apart (CatalogTable.header_level: "women" of "women > percent"
    beside "men > percent", the group "which of the two was more likely" asks for; HiTab's dev questions, 2026-12-04:
    16 of 300 ask it of two columns and name that cell), else the period among its name's words (period_apart)."""
    positions = tuple(positions)
    level = table.header_level(positions)
    if level is None:
        return period_apart(table, positions)
    return {table.columns[position].name: table.columns[position].path[level] for position in positions}


def _sheet_columns(program: Program) -> tuple[Col | None, ...]:
    """The column whose cells stand at each place of a program's rows, as its query shows them (_displayed): a shown
    column, a group's key; None for a key read by its day, its month or its year. Places past them hold figures."""
    if isinstance(program, Show) or (isinstance(program, Rank) and program.entity == ENTITY_LINE and program.place is None):
        return program.shown
    if isinstance(program, Groups):
        return (program.key,) if program.listing else ()
    if isinstance(program, Breakdown):
        return program.groups if program.grain is None else (None, *program.groups[1:])
    if isinstance(program, Rank) and program.entity == ENTITY_GROUP and program.place is None and program.grain is None and not program.items and not program.bands:
        return (program.key,) if program.also is None else (program.key, program.also)
    return ()


def _tabs_named(program: Program, rows: tuple[tuple, ...], catalog) -> tuple[tuple, ...]:
    """``rows`` with each cell naming the tab a line stands on by the name its person gave that tab (``catalog`` shown
    by them: Catalog.titled): "Jan 2026" for the group jan_2026 of three months' tabs read as one."""
    named = {at: catalog.table(column.table) for at, column in enumerate(_sheet_columns(program))
             if column is not None and column.position == catalog.table(column.table).tab_position}
    if not named:
        return rows
    return tuple(tuple(named[at].tab_name(named[at].tab_position, cell) if at in named else cell for at, cell in enumerate(row)) for row in rows)


def arranged(program: Program, rows) -> tuple[tuple, ...]:
    """The rows with their cells in the order the answer gives them: the top group's figure first, the group beside it,
    where the program answers with the figure (Rank.figure); every other program's as run. Two candidates give one
    answer where these are the same rows (engine/program/answer.py _listing keys a candidate by them): how a cell is
    then written (answered: Yes for True, "£5.00" for 5) tells no answer from another, the order of its cells does."""
    rows = tuple(tuple(row) for row in rows)
    if isinstance(program, Rank) and program.entity == ENTITY_GROUP and program.figure:
        return tuple((row[1], row[0], *row[2:]) for row in rows)
    return rows


def answered(program: Program, rows, catalog) -> tuple[tuple, ...]:
    """The rows as the answer gives them, the choice having read them as shown (_displayed): a verdict says Yes or No,
    a cell the answer takes from a column of numbers or days (a shown cell, the top line's, a column's lowest or
    highest) reads as the sheet writes it ("£5.00", "April 27, 1966") where the column writes that value one way, a
    tab by the name its person gave it (_tabs_named), and the column a rank across columns names is called by what
    tells it apart from the others compared (told_apart)."""
    rows = tuple(tuple(row) for row in rows)
    if not rows:
        return rows
    rows = _tabs_named(program, rows, catalog)
    if isinstance(program, Rank) and program.entity == ENTITY_PEER:
        apart = told_apart(catalog.table(program.table), program.peers)
        return tuple((apart.get(row[0], row[0]), *row[1:]) for row in rows) if apart else rows
    if isinstance(program, Rank) and program.entity == ENTITY_GROUP and program.figure:     # the top group's figure, the group beside it
        return arranged(program, rows)
    if isinstance(program, Check) and program.said is None:
        return tuple((("Yes" if row[0] == "True" else "No" if row[0] == "False" else row[0]), *row[1:]) for row in rows)
    sources: tuple = ()
    if isinstance(program, Show) and not program.every and not program.magnitude:     # a size is a number, in no cell's writing
        sources = program.shown
    elif isinstance(program, Rank) and program.entity == ENTITY_LINE and program.place is None:     # a place is a number, in no cell's writing
        sources = program.shown + ((program.measure,) if isinstance(program.measure, Col) else ())
    elif isinstance(program, Agg) and program.function in (MIN, MAX) and isinstance(program.measure, Col):
        sources = (program.measure,)
    if not sources:
        return rows
    writings = [_writings(catalog.table(column.table), column.position) for column in sources]
    return tuple(tuple(writings[at].get(_cell_key(cell), cell) if at < len(writings) and cell is not None else cell
                       for at, cell in enumerate(row)) for row in rows)


def _cell_key(cell) -> tuple:
    if isinstance(cell, (int, float)) and not isinstance(cell, bool):
        return ("number", float(cell))
    text = str(cell)
    try:
        return ("number", float(text))
    except ValueError:
        return ("day", text)


_PLAIN_WRITING = re.compile(r"^[\d\s.,+\-−]*$")     # digits, separators and signs: a number written plainly
# a day written as a timestamp at its first instant, at no offset ("1936-07-09 00:00:00+00:00", "2011-07-22T00:00Z"):
# the day itself, as a system exports a column of days, and the answer gives the day (DataBench's find set, Central/14:
# "the dates of the top 4 highest maximum temperatures" are 1936-07-09 ...)
_MIDNIGHT = re.compile(r"\d{4}-\d{2}-\d{2}[ T]00:00(?::00(?:\.0+)?)?(?:Z|[+-]00:?00)?")


def _writings(table, position: int) -> dict[tuple, str]:
    """{a number or day of the column's cells -> how the sheet writes it}, for the values every line holding them
    writes one way and writes with more than digits, separators and signs ("£3.00", "April 27, 1966", "12%"): a number
    written plainly ("18,123") or a day as ISO keeps its stored value."""
    held: dict[tuple, set[str]] = {}
    for at, line in enumerate(table.lines):
        cell = line.cells.get(position)
        raw = table.tab_name(position, cell.raw) if cell is not None else None
        written = " ".join(raw.split()) if isinstance(raw, str) else table.written[position][at]
        number, day = table.numbers[position][at], table.days[position][at]
        key = ("number", float(number)) if number is not None else ("day", day) if day is not None else None
        if key is not None and written not in (None, ""):
            held.setdefault(key, set()).add(str(written))
    return {key: next(iter(texts)) for key, texts in held.items()
            if len(texts) == 1 and not _PLAIN_WRITING.match(next(iter(texts))) and not _MIDNIGHT.fullmatch(next(iter(texts)))}


def run_dual(program: Program, tables: RequestTables, *, slug: str = "program", python_row_limit: int = 10_000,
             mode: ExecutionMode = ExecutionMode.VERIFY) -> Result:
    """The chosen program through both deterministic emitters: the SQL program and the Python program run on one snapshot, every stage compared. A disagreement raises VerificationMismatch.
    mode: the emitters run (ExecutionMode: VERIFY, both; an evaluator passes the mode serving is set to, engine/config.py
    deterministic_execution_mode, so a table past the Python program's row limit runs as serving runs it)."""
    prepare(program, tables)
    shared = SharedConnection(tables.connection)
    engine = create_engine("sqlite+pysqlite://", creator=lambda: shared, poolclass=StaticPool)
    plan = to_plan(program, tables.catalog, slug)
    estimated = sum(len(tables.catalog.table(table_id).lines) for table_id in tables_of(program))
    result = DeterministicAnalysis(plan, conversation_schema="main", dataset_version="sheet").run(engine, mode=mode, estimated_rows=estimated, python_row_limit=python_row_limit)
    return Result(displayed(program, [tuple(row.values()) for row in result.rows], tables))


__all__ = ["Result", "SQL_DIALECT", "arranged", "displayed", "prepare", "run", "run_dual"]
