"""Running a program on the request's tables: through the typed AST for the candidates the verifier reads, and through the dual deterministic emitters, both programs checked against each other, for a chosen one."""
from __future__ import annotations

import calendar
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from engine.deterministic import DeterministicAnalysis, ExecutionMode
from engine.numeric import DecimalText
from engine.prepared import SharedConnection
from engine.program.catalog import Catalog, CatalogTable
from engine.program.index import index_of
from engine.program.language import Agg, Breakdown, Calc, Check, Col, Groups, Program, Rank, Show, Stated, one_by_one, tables_of
from engine.program.lowering import to_plan, to_query
from engine.program.names import ENTITY_GROUP, ENTITY_LINE, ENTITY_PEER, GRAIN_CALENDAR_MONTH, GRAIN_MONTH, GRAIN_WEEKDAY, MAX, MIN
from engine.program.names import COLUMN_COUNT
from engine.program.store import RequestTables, stored_positions
from engine.sheet.values import digits_kept, parse_period, without_time
from engine.sql_ast import output_types, render_query, weekday_name, weighs_a_figure

# The digits of a decimal number a float holds: a figure is shown at these, so 1.0000000000000002 is the 1 the answer gives,
# and two ways to one figure are one answer.
FLOAT_DIGITS = 15


@dataclass(frozen=True, slots=True)
class Result:
    """A program's answer: rows of cells as the sheet wrote them, its own spelling restored where the program keyed by the fold."""
    rows: tuple[tuple, ...]


def needs_peers(program: Program) -> tuple[str, ...]:
    """The tables whose melted view a program reads: a rank across peer columns, a figure of them cell by cell, or one of each."""
    if isinstance(program, Stated):
        return needs_peers(program.figure)
    if isinstance(program, (Calc, Check)):
        return tuple(table for side in (program.left, program.right) if side is not None for table in needs_peers(side))
    if isinstance(program, Agg):
        return (program.table,) if program.cells else ()
    if isinstance(program, Breakdown):
        return (program.table,) if program.by_column else ()
    if isinstance(program, Rank) and program.blanks:     # its own columns' blank cells, which no melted view of filled cells holds
        return ()
    return (program.table,) if isinstance(program, Rank) and program.entity == ENTITY_PEER else ()


def needs_items(program: Program) -> tuple[tuple[str, int], ...]:
    """The list columns whose items a program reads (items_table), each (table, position): a rank of a list's items, a count
    of them apart."""
    if isinstance(program, Stated):
        return needs_items(program.figure)
    if isinstance(program, (Calc, Check)):
        return tuple(held for side in (program.left, program.right) if isinstance(side, (Agg, Rank, Calc, Check, Stated)) for held in needs_items(side))
    if not (isinstance(program, (Agg, Rank)) and program.items):
        return ()
    return ((program.table, (program.key if isinstance(program, Rank) else program.measure).position),)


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
    for table_id, position in needs_items(program):
        tables.ensure_items(table_id, position)
    for table_id in needs_columns(program):
        tables.ensure_columns(table_id)
    for table_id in needs_blanks(program):
        tables.ensure_blanks(table_id)
    return query


def _reads(program: Program, tables: RequestTables) -> dict[str, set[int]]:
    """The stored columns a program reads, by table; none of a program no query can be written for, and none its table does
    not have: its own run says so (engine/program/verifier.py verify_one), and stops no other."""
    try:
        read = stored_positions(to_query(program, tables.catalog), tables.catalog)
        return {table_id: {position for position in positions if position < len(tables.catalog.table(table_id).columns)} for table_id, positions in read.items()}
    except Exception:
        return {}


def hold(programs: Iterable[Program], tables: RequestTables) -> None:
    """The stored columns several programs read, written in one go: a question's candidates read many columns of a sheet
    among them, and each written when the first candidate read it was one more rewriting of every line."""
    read: dict[str, set[int]] = {}
    for program in programs:
        for table_id, positions in _reads(program, tables).items():
            read.setdefault(table_id, set()).update(positions)
    for table_id, positions in read.items():
        tables.ensure(table_id, sorted(positions))


_LETTERS = re.compile(r"[^\W\d_]+")     # a run of letters of any script


def _words_of(text: str) -> set[str]:
    """The words of a cell, of any script: a run of letters with the marks that stand on them ("मार्च" is one, though half
    its signs are no letters), an abbreviation with the dots inside it ("ต.ค."). A letter alone is a word only where its
    script has no capitals ("月")."""
    words, at = set(), ""
    for sign, after in zip(text, f"{text[1:]} "):
        if sign.isalpha() or at and (unicodedata.category(sign).startswith("M") or sign == "." and (after.isalpha() or "." in at)):
            at += sign
            continue
        words.add(at)
        at = ""
    return {word for word in (words | {at}) - {""} if len(word) > 1 or word.lower() == word.upper()}


def month_words(table: CatalogTable, position: int) -> dict[int, str]:
    """Each month of any year a date column holds, as its cells write it: the one run of letters that every cell of that
    month holds and no cell of another month does ("October" in "October 5, 1978" and "Sun, October 12, 1978"; "Sept"
    in "Sept. 28"). A month whose cells share no such run, or more than one, is not named, nor one a cell writes in
    digits beside its day, whatever letters stand there too: the T of "2025-03-04T09:15" (March was "T", the review of
    2026-12-26), the PM of "4/2/2025 3:00 PM", a weekday. The time behind a day says nothing of its month: the 10 of "5
    octobre 2025 10:30" is an hour. Read once a column, which every answer listed over its months names them by."""
    held = table.__dict__.setdefault("_months_written", {})
    if position not in held:
        held[position] = _months_of(table, position)
    return held[position]


def _months_of(table: CatalogTable, position: int) -> dict[int, str]:
    every: dict[int, set[str]] = {}     # the runs each of the month's cells holds
    some: dict[int, set[str]] = {}      # the runs any of its cells holds
    for raw, day in dict.fromkeys((cell.raw, day) for line, day in zip(table.lines, table.days[position])
                                  if (cell := line.cells.get(position)) is not None and isinstance(cell.raw, str) and day and len(day) >= 7):     # the text as written, a typed day's too
        text = without_time(raw)
        month, runs = int(day[5:7]), _words_of(text)
        digits = [int(number) for number in re.findall(r"\d+", text)]
        in_digits = month in digits and int(day[8:10] or month) in [*digits[:digits.index(month)], *digits[digits.index(month) + 1:]]
        every[month] = every.get(month, runs) & (set() if in_digits else runs)
        some[month] = some.get(month, set()) | runs
    named = {}
    for month, runs in every.items():
        alone = runs.difference(*(held for at, held in some.items() if at != month))
        if len(alone) == 1:
            named[month] = alone.pop()
    return named


def month_names(table: CatalogTable, position: int, *months: int) -> list[str]:
    """Months of any year by name: as the column's cells write them, where they write each of these ("Feb"), else the
    calendar's names, so that no two of one line are of two kinds ("Jul to December")."""
    words = month_words(table, position)
    return [words[month] if all(other in words for other in months) else calendar.month_name[month] for month in months]


def day_words(table: CatalogTable, position: int, day: str) -> str:
    """A day of a column written without a year (Column.no_year) as its cells write one: the text of the first cell that
    holds it ("February 21"), else its month's name and its number ("June 30"), or both in digits as a cell of digits
    alone writes them ("6/30" beside "8/23"). The year it stands in is none of the sheet's, and no answer names it."""
    month, number = int(day[5:7]), int(day[8:10])
    kept = table.__dict__.setdefault("_days_written", {})       # {position: ({each day: the first cell that holds it}, the first cell in digits alone and its day)}
    if position not in kept:
        cells = dict.fromkeys((str(text), held) for text, held in zip(table.written[position], table.days[position]) if held)
        kept[position] = ({held: text for text, held in reversed(cells)},
                          next(((text, held) for text, held in cells if not _LETTERS.search(text) and len(set(map(int, digits := re.findall(r"\d+", text)))) == len(digits) == 2), None))
    texts, in_digits = kept[position]
    if day in texts:
        return texts[day]
    if in_digits is not None:
        text, held = in_digits
        digits = re.findall(r"\d+", text)
        first, second = (month, number) if int(digits[0]) == int(held[5:7]) else (number, month)
        width = 2 if any(run.startswith("0") for run in digits) else 1
        written = iter((f"{first:0{width}d}", f"{second:0{width}d}"))
        return re.sub(r"\d+", lambda _run: next(written), text)
    return f"{month_names(table, position, month)[0]} {number}"


def _without_year(program: Breakdown | Rank | Groups, key: Col, rows, tables: RequestTables) -> list:
    """The rows of a figure by month, or of the months a figure keeps, each month of a column written without a year (Column.no_year) by its name alone:
    "2001-08" was no month of the races' sheet, which writes "August 9"."""
    table = tables.catalog.table(key.table)
    if program.grain != GRAIN_MONTH or not table.columns[key.position].no_year:
        return list(rows)
    return [(*month_names(table, key.position, int(row[0][5:7])), *row[1:]) if row[0] is not None else row for row in rows]


def figure_written(program: Program, catalog: Catalog) -> Callable[[object], str] | None:
    """How an answer writes the program's figure where the sheet's cells write it in a way of their own: a time (the hours
    worked in February are 81:04: Catalog.figure_times), a day with no year or one of a column that writes months, quarters
    or years (Catalog.figure_day): the latest of "Mar 2025" and "Dec 2025" is "Dec 2025", and was 2025-12-01, a day no cell
    of the sheet writes (2026-12-26). None for any other."""
    times = None if isinstance(program, Show) else catalog.figure_times(program)
    if times is not None:
        column, length = times
        return lambda figure: catalog.table(column.table).time_text(column.position, float(figure), length)
    dated = catalog.figure_day(program)
    if dated is None:
        return None
    table = catalog.table(dated.table)
    return (lambda day: day_words(table, dated.position, str(day))) if table.columns[dated.position].no_year else lambda day: table.period_text(dated.position, str(day))


def blank_cell_shown(program: Program, catalog: Catalog) -> bool:
    """Whether a row of blanks a program returns is the sheet's own blank cells: one line's cells shown ("when was order 312
    shipped", with nothing in its Shipped), or a figure whose lines are there and leave the cells it is of blank ("the total
    bonus of the south team", whose two people have none written, was offered as nobody being so; 2026-12-26). A figure
    no line is of, and one its filled cells cannot give (the deviation of one number, a share of nothing), are none."""
    if isinstance(program, Show):
        return not program.listing and not program.every
    return _cells_read(program, catalog) == _BLANK


_NO_LINE, _BLANK, _FILLED = "no line", "blank", "filled"


def _cells_read(program: Program, catalog: Catalog) -> str:
    """What the lines a figure keeps hold in the cells it reads: _NO_LINE where none is kept, _BLANK where every one
    leaves them blank; of a figure worked out from two others, what the emptier of them reads."""
    if isinstance(program, Stated):
        return _cells_read(program.figure, catalog)
    if isinstance(program, Calc):
        sides = {_cells_read(side, catalog) for side in (program.left, program.right)}
        return next(read for read in (_NO_LINE, _BLANK, _FILLED) if read in sides)
    if not isinstance(program, (Agg, Show)) or program.absent is not None:
        return _FILLED
    index = index_of(catalog.table(program.table))
    kept = index.table.lines_read(program.where) if not getattr(program, "summaries", False) else index.table.all_mask
    for condition in program.where:
        kept &= index.mask(condition)
    measure = program.measure if isinstance(program, Agg) else program.shown[0] if program.shown else None
    return _NO_LINE if not kept else _FILLED if kept & index.measured(measure) else _BLANK


def _displayed(program: Program, rows, tables: RequestTables) -> tuple[tuple, ...]:
    """Rows with the sheet's spelling back, a time or a day with no year as the sheet writes one (figure_written), and no row
    at all for a result that says nothing: a sum over no lines is one row of NULL. The blank cells of a line shown, or of
    the lines a figure is of, are a row (blank_cell_shown)."""
    if isinstance(program, Rank) and program.place is not None:
        # the place the named line or group holds: no line or group counted says it is not among those ranked, and has none
        rows = [tuple(row) for row in rows]
        return tuple(rows) if rows and rows[0][0] is not None and float(rows[0][0]) > 0 else ()
    if isinstance(program, Rank) and program.entity == ENTITY_LINE and not program.several and (program.nth == 1 or (program.tie is None and not program.values)):
        rows = [tuple(row[1:]) for row in rows]      # the line number that put tied lines in sheet order (lowering.TIED_LINE)
    if not rows or all(all(cell is None for cell in row) for row in rows):
        return tuple(tuple(row) for row in rows) if rows and blank_cell_shown(program, tables.catalog) else ()
    # the figures stand last in their row: one, or several side by side, each as its own column writes it
    parts = one_by_one(program)
    writers = [figure_written(part, tables.catalog) for part in (parts[:len(program.figures)] if parts else (program,))]
    if program_columns := isinstance(program, Breakdown) and program.by_column:     # one row a column: written so only where every column is
        writers = writers if all(figure_written(part, tables.catalog) is not None for part in parts) else [None] * len(writers)
    if any(writers):
        rows = [(*row[:len(row) - len(writers)], *(cell if cell is None or write is None else write(cell) for cell, write in zip(row[len(row) - len(writers):], writers))) for row in rows]
    if program_columns:          # each column by the sheet's column it stands in, where it is a part of its cells
        stood = tables.catalog.table(program.table).stands_in(tuple(column.position for column in program.measure.columns))
        return tuple((stood.get(row[0], row[0]), *row[1:]) for row in rows)
    if isinstance(program, Groups) and (program.grain is None or not program.listing):          # how many groups are kept, or their keys in the sheet's spelling
        if not program.listing:
            return tuple(tuple(row) for row in rows)
        spellings = [tables.catalog.table(program.table).written_spelling[column.position] for column in (program.key, program.named) if column is not None]
        return tuple(tuple(words.get(cell, cell) for words, cell in zip(spellings, row)) for row in rows)
    if isinstance(program, Check) and program.said is not None:     # the question's word that holds; equal says neither
        verdict = float(rows[0][0])
        return ((program.said[0],),) if verdict > 0 else ((program.said[1],),) if verdict < 0 else ()
    if isinstance(program, Check):          # a verdict, 1 or 0 from either program, reads as the yes or no it is
        return (("True" if rows[0][0] else "False",),)
    if isinstance(program, Breakdown):      # each group's cells by their fold, back in the sheet's spelling
        spellings = [tables.catalog.table(column.table).written_spelling[column.position] if at or not program.bands else {} for at, column in enumerate(program.groups)]     # a stated range is its own text
        width = len(spellings)
        if program.grain == GRAIN_WEEKDAY:      # the first key's day of the week, by its name
            rows = [(weekday_name(row[0]), *row[1:]) for row in rows]
        rows = _without_year(program, program.groups[0], rows, tables) if width else rows
        return tuple(tuple(words.get(cell, cell) for words, cell in zip(spellings, row[:width])) + tuple(row[width:]) for row in rows)
    if isinstance(program, (Rank, Groups)) and program.grain == GRAIN_WEEKDAY:
        return tuple((weekday_name(row[0]), *row[1:]) for row in rows)
    if isinstance(program, (Rank, Groups)) and program.grain == GRAIN_MONTH:
        return tuple(tuple(row) for row in _without_year(program, program.key, rows, tables))
    if isinstance(program, (Rank, Groups)) and program.grain == GRAIN_CALENDAR_MONTH:     # the month by name, as the column writes it where it does
        table = tables.catalog.table(program.key.table)
        return tuple((month_names(table, program.key.position, int(row[0]))[0] if row[0] is not None else None, *row[1:]) for row in rows)
    if isinstance(program, Rank) and program.entity == ENTITY_PEER and program.peers:     # one part of several columns' cells by the sheet's column it stands in
        stood = tables.catalog.table(program.table).stands_in(program.peers)
        return tuple((stood.get(row[0], row[0]), *row[1:]) for row in rows)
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
    elif isinstance(program, Rank) and program.entity == ENTITY_GROUP and program.grain is None and not program.items and not program.bands:     # a month, a quarter or a year, an item, a stated range, is its own text
        keyed = program.key
    if keyed is None:
        return tuple(tuple(row) for row in rows)
    words = tables.catalog.table(keyed.table).written_spelling[keyed.position]
    return tuple((words.get(row[0], row[0]), *row[1:]) for row in rows)


def run(program: Program, tables: RequestTables) -> Result:
    """The program through the typed AST, as a candidate runs: on SQLite's floats, which read a large table five times as
    fast as exact decimals do, but for a query that weighs a number it works out (sql_ast.weighs_a_figure), which floats
    can settle the wrong way: "how many products cost at least three times their cost" was 2 to the choice and 6 to the
    person (review, 2026-12-25)."""
    query = prepare(program, tables)
    numeric = [kind.numeric for kind in output_types(query)]
    rows = tables.execute(render_query(query, dialect="sqlite_decimal" if weighs_a_figure(query) else "standard"))
    return Result(_displayed(program, [tuple(_figure(cell) if number else cell for cell, number in zip(row, numeric)) for row in rows], tables))


def _figure(cell):
    """A number a candidate's query returned, a float at its FLOAT_DIGITS; None and any other cell as it is."""
    if isinstance(cell, str):
        try:
            cell = float(cell)
        except ValueError:
            return cell
    return float(f"{cell:.{FLOAT_DIGITS}g}") if isinstance(cell, float) else cell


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


def answer_order(program: Program) -> tuple[int, ...] | None:
    """The place in a program's query of each of its answer's columns, None where they stand in the query's own order:
    the top group's figure asked stands before the group ("how many goals did the top scorer score": 15, Ann Lee)."""
    return (1, 0) if isinstance(program, Rank) and program.entity == ENTITY_GROUP and program.figure else None


def sheet_columns(program: Program) -> tuple[Col | None, ...]:
    """The column whose cells stand at each place of a program's rows, as its query shows them (_displayed): a shown
    column, a group's key; None for a key read by its day, its month or its year. Places past them hold figures."""
    if isinstance(program, Show) or (isinstance(program, Rank) and program.entity == ENTITY_LINE and program.place is None):
        return program.shown
    if isinstance(program, Groups):
        return (program.key,) if program.listing and program.grain is None else ()
    if isinstance(program, Breakdown):
        return program.groups if program.grain is None and not program.bands else (None, *program.groups[1:])
    if isinstance(program, Rank) and program.entity == ENTITY_GROUP and program.place is None and program.grain is None and not program.items and not program.bands:
        return (program.key,) if program.also is None else (program.key, program.also)
    return ()


def _tabs_named(program: Program, rows: tuple[tuple, ...], catalog) -> tuple[tuple, ...]:
    """``rows`` with each cell naming the tab a line stands on by the name its person gave that tab (``catalog`` shown
    by them: Catalog.titled): "Jan 2026" for the group jan_2026 of three months' tabs read as one."""
    named = {at: catalog.table(column.table) for at, column in enumerate(sheet_columns(program))
             if column is not None and column.position == catalog.table(column.table).tab_position}
    if not named:
        return rows
    return tuple(tuple(named[at].tab_name(named[at].tab_position, cell) if at in named else cell for at, cell in enumerate(row)) for row in rows)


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
    compared = (program.peers if isinstance(program, Rank) and program.entity == ENTITY_PEER else
                tuple(column.position for column in program.measure.columns) if isinstance(program, Breakdown) and program.by_column else ())
    if compared:
        apart = told_apart(catalog.table(program.table), compared)
        return tuple((apart.get(row[0], row[0]), *row[1:]) for row in rows) if apart else rows
    if (order := answer_order(program)) is not None:
        return tuple(tuple(row[at] for at in order) for row in rows)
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
    writings = [_writings(catalog.table(column.table), column.position, isinstance(program, Show) and program.listing) for column in sources]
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


def _writings(table, position: int, listed: bool) -> dict[tuple, str]:
    """{a number or day of the column's cells -> how the sheet writes it}, for the values every line holding them
    writes one way and writes with more than digits, separators and signs ("£3.00", "April 27, 1966", "12%"), or with
    digits a number does not give back ("02139", values.digits_kept): a number written plainly ("18,123") or a day as ISO
    keeps its stored value. A cell that writes a time after its day is that moment (CatalogTable.printed), and that day where
    no other cell of the day writes another; but of the different days a program lists (``listed``) none is one cell's
    writing: "on which days" gave "2024-02-10" and "2024-02-11 07:00", one job alone having begun on the second."""
    held: dict[tuple, set[str]] = {}
    printed = table.printed(position)
    for at, line in enumerate(table.lines):
        cell = line.cells.get(position)
        raw = table.tab_name(position, cell.raw) if cell is not None else None
        written = " ".join(raw.split()) if isinstance(raw, str) else table.written[position][at]
        number, day = table.numbers[position][at], table.days[position][at]
        stamped = position in table.stamp_columns
        keys = [("number", float(number))] if number is not None else [] if day is None else [("day", printed[at]), *([] if listed else [("day", day)])] if stamped else [("day", day)]
        for key in keys if written not in (None, "") else ():
            held.setdefault(key, set()).add(str(written))
    return {key: next(iter(texts)) for key, texts in held.items()
            if len(texts) == 1 and (not _PLAIN_WRITING.match(text := next(iter(texts))) or digits_kept(text)) and not _MIDNIGHT.fullmatch(text)}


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


__all__ = ["Result", "displayed", "prepare", "run", "run_dual"]
