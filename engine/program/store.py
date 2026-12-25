"""The request's SQLite tables for a catalog: one physical table per catalog table, loaded on first use, plus the melted view a peer rank reads.

They live on the request's one database (engine/prepared.py RequestDatabase.program_tables) beside the request's own tables, and every name
starts with an underscore, which no request table's canonical name does (engine/request_validation.canonical_table_name strips it): catalog
table t3 is the SQL table _t3. It holds, per line: _line (its order), _role, _label (fold) and _label_len, _section (fold), _section_text, _section_path (fold). Per column at position p: c{p}_t the cell as an answer prints it (as the sheet wrote it, CatalogTable.written), c{p}_f its fold, c{p}_n its number as the sheet's binary float, which SQLite computes natively for the candidates and both deterministic programs read as its
shortest decimal for a chosen one (ColumnSpec.binary_float), c{p}_d its ISO day. A blank is NULL in all four. A column of prose (CatalogTable.prose_columns) also holds c{p}_w, its cell's number of words, and, a list aside, c{p}_c, its cell's number of characters; any other text column (CatalogTable.character_columns) holds c{p}_c, and c{p}_w, once a query measures it by its length (RequestTables.ensure_lengths). _t3_peers holds one row per line and column: _line, _role, _label, _section, _name, _f, _n. "_one" is the one row
a calculation selects from. Identifiers are ours, so nothing a sheet writes reaches SQL except as a bound value or a typed literal.

A position's columns are stored once a query reads them (``stored_positions``; RequestTables.ensure), so a table of any width fits: SQLite
holds at most 2,000 columns in a table, four of them a position, and a table the request's links connect can reach more (the census
workbook's tab of flows, four keys into a table of 119 columns: 500 positions).

A column of days whose cells write a time of day (CatalogTable.time_columns) also holds c{p}_h, its cell's hour of the day
(0 to 23), once a query reads it (RequestTables.ensure_hours): a part of the day compares it and the hour groups group by it.

Two views of the sheet itself, laid out as _t3_peers is, are loaded once a query reads them: _t3_columns holds one row per own
column of the table (columns_table), and _t3_blanks one row per blank cell of an own column on a line (blanks_table).
"""
from __future__ import annotations

import re
import sqlite3

from engine.prepared import connect
from engine.program.catalog import Catalog, CatalogTable
from engine.program.semantics import band_of, bands_name
from engine.sql_ast import column_refs


def text_column(position: int) -> str:
    return f"c{position}_t"


def fold_column(position: int) -> str:
    return f"c{position}_f"


def number_column(position: int) -> str:
    return f"c{position}_n"


def day_column(position: int) -> str:
    return f"c{position}_d"


def sql_table(table_id: str) -> str:
    """The SQL table of a catalog table."""
    return f"_{table_id}"


def table_id_of(sql_name: str) -> str:
    """The catalog table a SQL table holds (sql_table's inverse); of a trail's side (trail_table), the table it is a
    side of."""
    side = trail_of(sql_name)
    return side[0] if side is not None else sql_name[1:]


def request_name(catalog: Catalog, sql_name: str, column: str) -> tuple[str, str]:
    """A store column as the request names it: the table by its tab's own name in the request (``table.tab``, never the
    name an answer shows it by: CatalogTable.titled), a column a position stores (text_column,
    fold_column, number_column, day_column, words_column) by its header, as the request's own schema names them; any
    other (a table no catalog table stores, a line's role or label) as it is."""
    held = catalog.by_id.get(table_id_of(sql_name)) if sql_name.startswith("_") else None
    if held is None:
        return sql_name, column
    position = position_of(column)
    return held.table.tab, held.column_name(position) if position is not None and position < len(held.table.columns) else column


def position_of(column: str) -> int | None:
    """The position whose stored column ``column`` is (text_column, fold_column, number_column, day_column,
    words_column), or None for a line's own column (_role, _label, ...)."""
    stored = _STORED.fullmatch(column)
    return int(stored.group(1)) if stored else None


def words_column(position: int) -> str:
    """A text column's number of words per line: stored with the position for prose (CatalogTable.prose_columns), for
    any other text column once a query measures it (RequestTables.ensure_lengths)."""
    return f"c{position}_w"


def characters_column(position: int) -> str:
    """A text column's number of characters per line (CatalogTable.character_columns): lists and number columns aside. Stored with a
    prose column's position, and for any other text column once a query measures it by its length (RequestTables.ensure_lengths)."""
    return f"c{position}_c"


def hour_column(position: int) -> str:
    """A time column's hour of the day per line, 0 to 23 (CatalogTable.time_columns: the whole hours of the line's
    minutes after midnight), NULL where the cell holds no time. Stored once a query reads it (RequestTables.ensure_hours):
    "how many respondents have a submitted at before 6 am" had no column to compare (2026-12-23)."""
    return f"c{position}_h"


def peers_table(table_id: str) -> str:
    return f"_{table_id}_peers"


def peers_of(sql_name: str) -> str | None:
    """The catalog table whose cells a melted view (peers_table) holds, else None."""
    held = sql_name[1:-len("_peers")] if sql_name.startswith("_") and sql_name.endswith("_peers") else None
    held = held or sheet_view_of(sql_name)     # a view of the sheet itself is named as a melted view is: its rows' column, a line's own columns
    return held if held and trail_of(f"_{held}") is None else None


def columns_table(table_id: str) -> str:
    """A table's own columns, one row each (RequestTables.ensure_columns): their name and their place, no split part and
    no column a link reaches (col -1). What "how many columns does the sheet have" counts."""
    return f"_{table_id}_columns"


def blanks_table(table_id: str) -> str:
    """The blank cells of a table's own columns, one row a cell of a line (RequestTables.ensure_blanks): a cell IsBlank
    reads as blank, its fold none. What "which column has the most missing values" counts, column by column."""
    return f"_{table_id}_blanks"


_SHEET_VIEWS = re.compile(r"_([a-z]\d+)_(columns|blanks)")


def sheet_view_of(sql_name: str) -> str | None:
    """The catalog table a view of the sheet itself (columns_table, blanks_table) is of, else None."""
    match = _SHEET_VIEWS.fullmatch(sql_name)
    return match.group(1) if match else None


LOOKUP, RATES = "lookup", "rates"
_TRAIL = re.compile(r"_([a-z]\d+)_(lookup|rates|[a-z]\d+)")
_RATE = re.compile(r"c(\d+)_(rate|day)")


def trail_table(table_id: str, part: str) -> str:
    """A side of store table ``table_id`` that a decided reading's trail joins (engine/program/lowering.py trail): its
    ``lookup`` (a view of the columns the request's links reach in the knowledgebase), a catalog table's id (a view of
    the columns a key holds from that table) or its ``rates`` (each converted column's rate and the rate's day)."""
    return f"_{table_id}_{part}"


def trail_of(sql_name: str) -> tuple[str, str] | None:
    """(store table id, part) of a trail_table name, else None."""
    match = _TRAIL.fullmatch(sql_name)
    return (match.group(1), match.group(2)) if match else None


def rate_column(position: int) -> str:
    """The rate a converted column's lines were read at (Catalog.conversions), in its trail's rates table."""
    return f"c{position}_rate"


def rate_day_column(position: int) -> str:
    """The day of that rate."""
    return f"c{position}_day"


def rate_of(column: str) -> tuple[int, str] | None:
    """(converted position, "rate" or "day") of a rates table's column, else None."""
    match = _RATE.fullmatch(column)
    return (int(match.group(1)), match.group(2)) if match else None


def items_table(table_id: str) -> str:
    """The melted view of a table's list columns: one row an item of a cell (CatalogTable.items)."""
    return f"_{table_id}_items"


def bands_table(table_id: str) -> str:
    """A table's lines by the stated ranges of its number columns: one row a line in a range (RequestTables.ensure_bands)."""
    return f"_{table_id}_bands"


ONE_ROW = "_one"
LINE = "_line"
ROLE = "_role"
LABEL = "_label"
LABEL_LENGTH = "_label_len"
SECTION_FOLD = "_section"
SECTION_TEXT = "_section_text"
SECTION_PATH = "_section_path"
PEER_NAME = "_name"
PEER_FOLD = "_f"
PEER_NUMBER = "_n"
POSITION = "position"     # a peer cell's column, by its place in the table
ITEM = "_item"
BANDS = "_bands"     # the stated ranges a row is of, by their edges (semantics.bands_name)
BAND = "_band"       # the range the line's number is in, as written ("18-30")


INTEGER, TEXT, REAL, DATE = "integer", "text", "real", "date"     # what a store column holds; a day is ISO text


LINE_LAYOUT = ((LINE, INTEGER), (ROLE, TEXT), (LABEL, TEXT), (LABEL_LENGTH, INTEGER), (SECTION_FOLD, TEXT), (SECTION_TEXT, TEXT), (SECTION_PATH, TEXT))
PEERS_LAYOUT = ((LINE, INTEGER), (ROLE, TEXT), (LABEL, TEXT), (SECTION_FOLD, TEXT), (SECTION_PATH, TEXT), (PEER_NAME, TEXT), (PEER_FOLD, TEXT), (PEER_NUMBER, REAL), (POSITION, INTEGER))
ITEMS_LAYOUT = ((LINE, INTEGER), ("position", INTEGER), (ITEM, TEXT))
BANDS_LAYOUT = ((LINE, INTEGER), ("position", INTEGER), (BANDS, TEXT), (BAND, TEXT))
_STORED = re.compile(r"c(\d+)_[tfndwch]")
_MEASURED = re.compile(r"c(\d+)_[cw]")
_TIMED = re.compile(r"c(\d+)_h")


def counted_with_position(table: CatalogTable) -> frozenset[int]:
    """The columns whose number of characters is stored with the position: prose, a list aside. Any other text column's
    is stored once a query measures it by its length (RequestTables.ensure_lengths), so a sheet of many text columns
    pays for no length a question did not ask (a 20,000-line sheet of 20 text columns took 47% longer to store with
    every column's characters, 2026-12-23)."""
    return frozenset(table.prose_columns) - frozenset(table.list_columns)


def position_layout(table: CatalogTable, positions, measured=frozenset()) -> list[tuple[str, str]]:
    """(name, kind) of the stored columns of ``positions`` (in their order): four each, a prose column's words and, a
    list aside, its characters (counted_with_position); and the words or the characters of the other text columns
    whose count column (words_column, characters_column) is in ``measured``, those a query measured by their length on
    this database (RequestTables.ensure_lengths)."""
    prose, counted, text = set(table.prose_columns), counted_with_position(table), table.character_columns
    columns = []
    for position in positions:
        columns.extend(((text_column(position), TEXT), (fold_column(position), TEXT), (number_column(position), REAL), (day_column(position), DATE)))
        if position in prose or (position in text and words_column(position) in measured):
            columns.append((words_column(position), REAL))
        if position in counted or (position in text and characters_column(position) in measured):
            columns.append((characters_column(position), REAL))
    return columns


def _position_cells(table: CatalogTable, positions) -> list[list]:
    """Each line's cells in position_layout's order, no column measured."""
    prose = set(table.prose_columns)
    words = {position: table.words(position) for position in positions if position in prose}
    characters = {position: table.characters(position) for position in positions if position in counted_with_position(table)}
    rows = []
    for i in range(len(table.lines)):
        row = []
        for position in positions:
            row.extend((table.written[position][i], table.folds[position][i], table.numbers[position][i], table.days[position][i]))
            if position in words:
                row.append(words[position][i])
            if position in characters:
                row.append(characters[position][i])
        rows.append(row)
    return rows


def stored_positions(query, catalog: Catalog) -> dict[str, set[int]]:
    """{catalog table id -> the positions whose stored columns ``query`` reads}: every store table the query reads a
    column of, its melted view (peers_table) aside, with no position where it reads its lines alone."""
    out: dict[str, set[int]] = {}
    for ref in column_refs(query):
        table_id = table_id_of(ref.table) if ref.table.startswith("_") else None
        if table_id not in catalog.by_id:
            continue
        held = out.setdefault(table_id, set())
        stored = _STORED.fullmatch(ref.name)
        if stored:
            held.add(int(stored.group(1)))
    return out


def measured_columns(query, catalog: Catalog) -> dict[str, set[str]]:
    """{catalog table id -> the count columns (words_column, characters_column) ``query`` reads}: the text columns it
    measures by their length."""
    out: dict[str, set[str]] = {}
    for ref in column_refs(query):
        table_id = table_id_of(ref.table) if ref.table.startswith("_") else None
        if _MEASURED.fullmatch(ref.name) and table_id in catalog.by_id:
            out.setdefault(table_id, set()).add(ref.name)
    return out


def timed_positions(query, catalog: Catalog) -> dict[str, set[int]]:
    """{catalog table id -> the positions whose hour column ``query`` reads}: the time columns it keeps lines by a part
    of the day of, or groups by the hour of."""
    out: dict[str, set[int]] = {}
    for ref in column_refs(query):
        table_id = table_id_of(ref.table) if ref.table.startswith("_") else None
        stored = _TIMED.fullmatch(ref.name)
        if stored and table_id in catalog.by_id:
            out.setdefault(table_id, set()).add(int(stored.group(1)))
    return out


_STORAGE = {INTEGER: "INTEGER", TEXT: "TEXT", REAL: "REAL", DATE: "TEXT"}


def column_lineage(catalog: Catalog) -> dict[tuple[str, str], tuple[str, str]]:
    """Each store column of a column that holds another column's values (Catalog.identities), as (SQL table, SQL
    column), mapped to the same store column of the column it holds them from: a plan reading either reads the same
    values (engine/decomposition.py binds merge keys by it)."""
    out = {}
    for (table_id, position), (root_id, root_position) in catalog.identities.items():
        for name_of in (text_column, fold_column, number_column, day_column):
            out[(sql_table(table_id), name_of(position))] = (sql_table(root_id), name_of(root_position))
    return out


def write_table(connection: sqlite3.Connection, name: str, table: CatalogTable, positions=(), temporary: bool = False) -> None:
    """Create the SQL table ``name`` holding ``table``'s lines with their line columns and the stored columns of
    ``positions`` (position_layout); ``temporary``: a TEMP table, which the connection alone sees
    (engine/program/connected.py reads the columns its links join on from one)."""
    positions = sorted(set(positions))
    columns = [*LINE_LAYOUT, *position_layout(table, positions)]
    definition = ", ".join(f'"{column}" {_STORAGE[kind]}' + (" PRIMARY KEY" if column == LINE else "") for column, kind in columns)
    connection.execute(f'CREATE {"TEMP " if temporary else ""}TABLE "{name}" ({definition})')
    cells = _position_cells(table, positions)
    rows = [[i, line.role, table.label_folds[i], len(table.label_folds[i]), table.section_folds[i], table.section_texts[i], table.section_paths[i], *cells[i]]
            for i, line in enumerate(table.lines)]
    connection.executemany(f'INSERT INTO "{name}" VALUES ({",".join("?" * len(columns))})', rows)


def add_positions(connection: sqlite3.Connection, name: str, table: CatalogTable, positions) -> None:
    """Add the stored columns of ``positions`` to the SQL table ``name`` (write_table), filled line by line."""
    positions = sorted(set(positions))
    columns = position_layout(table, positions)
    for column, kind in columns:
        connection.execute(f'ALTER TABLE "{name}" ADD COLUMN "{column}" {_STORAGE[kind]}')
    assignments = ", ".join(f'"{column}" = ?' for column, _kind in columns)
    connection.executemany(f'UPDATE "{name}" SET {assignments} WHERE "{LINE}" = ?',
                           ([*row, i] for i, row in enumerate(_position_cells(table, positions))))


class RequestTables:
    """A catalog's tables on one SQLite connection: the request's database (engine/prepared.py), else a private one. Tables load on first use, since a question
    reaches few of a workbook's tables."""

    def __init__(self, catalog: Catalog, connection: sqlite3.Connection | None = None):
        self.catalog = catalog
        self.connection = connection if connection is not None else connect()
        self.connection.execute(f'CREATE TABLE "{ONE_ROW}" ("one" INTEGER)')
        self.connection.execute(f'INSERT INTO "{ONE_ROW}" VALUES (1)')
        self._held: dict[str, set[int]] = {}      # a loaded table -> the positions it stores
        self._measured: dict[str, set[str]] = {}  # a loaded table -> the count columns of text positions a query measured (ensure_lengths)
        self._timed: dict[str, set[int]] = {}     # a loaded table -> the time positions whose hour a query read (ensure_hours)
        self._sides: dict[tuple[str, str], set[int]] = {}     # a trail side (table, part) -> the positions it shows
        self._peers_loaded: set[str] = set()
        self._items_loaded: set[str] = set()
        self._bands_loaded: set[tuple] = set()
        self._sheet_loaded: set[str] = set()     # each view of the sheet itself loaded (columns_table, blanks_table)

    def ensure(self, table_id: str, positions=()) -> None:
        """The SQL table of ``table_id`` loaded, with the stored columns of ``positions``: its lines on first use, a
        position's columns once something reads it (stored_positions)."""
        held = self._held.get(table_id)
        table = self.catalog.table(table_id)
        if held is None:
            write_table(self.connection, sql_table(table_id), table, positions)
            self._held[table_id] = set(positions)
        else:
            missing = set(positions) - held
            if not missing:
                return
            add_positions(self.connection, sql_table(table_id), table, missing)
            held.update(missing)
        self.connection.commit()

    def ensure_query(self, query) -> None:
        """Every store table ``query`` reads, with the positions it reads and the words or characters of those it measures."""
        for table_id, positions in stored_positions(query, self.catalog).items():
            self.ensure(table_id, positions)
        for table_id, columns in measured_columns(query, self.catalog).items():
            self.ensure_lengths(table_id, columns)
        for table_id, positions in timed_positions(query, self.catalog).items():
            self.ensure_hours(table_id, positions)

    def ensure_lengths(self, table_id: str, columns) -> None:
        """The count columns (words_column, characters_column) a query reads of text positions that do not hold them
        already (a prose column's words, counted_with_position's characters): added to the table and filled line by
        line, once."""
        table = self.catalog.table(table_id)
        held = self._measured.setdefault(table_id, set())
        prose, counted = set(table.prose_columns), counted_with_position(table)
        missing = []
        for column in sorted(set(columns) - held):
            position = position_of(column)
            words = column == words_column(position)
            if position in table.character_columns and position not in (prose if words else counted):
                missing.append((column, position, words))
        if not missing:
            return
        self.ensure(table_id, sorted({position for _column, position, _words in missing}))
        name = sql_table(table_id)
        for column, position, words in missing:
            counts = table.words(position) if words else table.characters(position)
            self.connection.execute(f'ALTER TABLE "{name}" ADD COLUMN "{column}" {_STORAGE[REAL]}')
            self.connection.executemany(f'UPDATE "{name}" SET "{column}" = ? WHERE "{LINE}" = ?', ((count, i) for i, count in enumerate(counts)))
        held.update(column for column, _position, _words in missing)
        self.connection.commit()

    def ensure_hours(self, table_id: str, positions) -> None:
        """The hour column (hour_column) of the time ``positions`` a query reads: added to the table and filled line by
        line, once, as a measured text's characters are."""
        table = self.catalog.table(table_id)
        held = self._timed.setdefault(table_id, set())
        missing = sorted((set(positions) & table.time_columns) - held)
        if not missing:
            return
        self.ensure(table_id, missing)
        name = sql_table(table_id)
        for position in missing:
            column = hour_column(position)
            self.connection.execute(f'ALTER TABLE "{name}" ADD COLUMN "{column}" {_STORAGE[INTEGER]}')
            self.connection.executemany(f'UPDATE "{name}" SET "{column}" = ? WHERE "{LINE}" = ?',
                                        ((None if minutes is None else minutes // 60, i) for i, minutes in enumerate(table.times(position))))
        held.update(missing)
        self.connection.commit()

    def ensure_peers(self, table_id: str) -> None:
        if table_id in self._peers_loaded:
            return
        self.ensure(table_id)
        table: CatalogTable = self.catalog.table(table_id)
        name = peers_table(table_id)
        definition = ", ".join(f'"{column}" {_STORAGE[kind]}' for column, kind in PEERS_LAYOUT)
        self.connection.execute(f'CREATE TABLE "{name}" ({definition})')
        rows = []
        for i, line in enumerate(table.lines):
            for position, column in enumerate(table.columns):
                folded = table.folds[position][i]
                if folded is None:
                    continue
                rows.append((i, line.role, table.label_folds[i], table.section_folds[i], table.section_paths[i], column.name, folded, table.numbers[position][i], position))
        self.connection.executemany(f'INSERT INTO "{name}" VALUES (?,?,?,?,?,?,?,?,?)', rows)
        self.connection.commit()
        self._peers_loaded.add(table_id)

    def ensure_trail(self, table_id: str, parts: dict[str, tuple[int, ...]], converted: tuple[int, ...] = ()) -> None:
        """The sides a decided reading's trail joins to store table ``table_id`` (trail_table): each part (``lookup``, or
        the id of a table a key holds columns from) a view of the table's lines with the stored columns of its
        positions, so the trail shows the very values both programs read; and for the ``converted`` positions a table
        of each line's rate and the rate's day (Catalog.conversions), the rate as the decimal text the conversion
        multiplied by. A side of a key's table is a table of its own, its key column the other table's own key cell
        of each line (Catalog.parents), so a combined sheet shows both tables' keys, and an own column of the other
        table that restates one of this table's its own cell of each line (Catalog.restates). A side holds every position a
        plan on this database asked of it (a decomposition's leaves each enter the table, and their fused plan reads
        them all)."""
        parts = {part: tuple(sorted(self._sides.setdefault((table_id, part), set()).union(positions))) for part, positions in parts.items()}
        converted = tuple(sorted(self._sides.setdefault((table_id, RATES), set()).union(converted)))
        for part, positions in parts.items():
            self._sides[(table_id, part)].update(positions)
        self._sides[(table_id, RATES)].update(converted)
        self.ensure(table_id, sorted({position for positions in parts.values() for position in positions} | set(converted)))
        table = self.catalog.table(table_id)
        for part, positions in parts.items():
            name = trail_table(table_id, part)
            # the other table's own key of each line, a key of this table's or one a key holds (Catalog.parent)
            keys = [position for position in positions if (self.catalog.parent(table_id, position) or (None,))[0] == part]
            # an own column of the other table that restates one of this table's (Catalog.restates): its cells, on
            # that table's side only
            restated = [position for position in positions if position not in keys and self.catalog.restates(table_id, position, part)]
            layout = position_layout(table, [position for position in positions if position not in keys and position not in restated], self._measured.get(table_id, ()))
            layout += [(hour_column(position), INTEGER) for position in positions if position not in keys and position not in restated and position in self._timed.get(table_id, ())]
            columns = ", ".join(f'"{column}"' for column, _kind in layout)
            if part not in self.catalog.by_id:
                self.connection.execute(f'DROP VIEW IF EXISTS "{name}"')
                self.connection.execute(f'CREATE VIEW "{name}" AS SELECT "{LINE}", {columns} FROM "{sql_table(table_id)}"')
                continue
            rows = self.connection.execute(f'SELECT "{LINE}"{", " if columns else ""}{columns} FROM "{sql_table(table_id)}" ORDER BY "{LINE}"').fetchall()
            parents = [self.catalog.parent(table_id, key) for key in keys]
            written = [(self.catalog.table(other).written[at], lines) for other, at, lines in parents]
            for position in restated:
                key, at = self.catalog.restates(table_id, position, part)
                other, _key, lines = self.catalog.parents[(table_id, key)]
                written.append((self.catalog.table(other).written[at], lines))
            layout += [(text_column(position), TEXT) for position in (*keys, *restated)]
            definition = ", ".join(f'"{column}" {_STORAGE[kind]}' for column, kind in layout)
            self.connection.execute(f'DROP TABLE IF EXISTS "{name}"')
            self.connection.execute(f'CREATE TABLE "{name}" ("{LINE}" INTEGER PRIMARY KEY, {definition})')
            self.connection.executemany(
                f'INSERT INTO "{name}" VALUES ({",".join("?" * (1 + len(layout)))})',
                ([*row, *(None if lines[row[0]] is None else cells[lines[row[0]]] for cells, lines in written)] for row in rows))
        if converted:
            name = trail_table(table_id, RATES)
            columns = [(rate_column(position), rate_day_column(position)) for position in converted]
            definition = ", ".join(f'"{rate}" TEXT, "{day}" TEXT' for rate, day in columns)
            self.connection.execute(f'DROP TABLE IF EXISTS "{name}"')
            self.connection.execute(f'CREATE TABLE "{name}" ("{LINE}" INTEGER PRIMARY KEY, {definition})')
            read = [self.catalog.conversions[(table_id, position)] for position in converted]
            self.connection.executemany(
                f'INSERT INTO "{name}" VALUES ({",".join("?" * (1 + 2 * len(read)))})',
                ([i, *(cell for rates in read for cell in (rates.rates[i], rates.days[i]))] for i in range(len(table.lines))))
        self.connection.commit()

    def ensure_items(self, table_id: str) -> None:
        """A table's lines and the melted view of its list columns' items (items_table): a line, a column's position,
        an item; a line holds an item as often as its cell lists it."""
        if table_id in self._items_loaded:
            return
        self.ensure(table_id)
        table: CatalogTable = self.catalog.table(table_id)
        name = items_table(table_id)
        definition = ", ".join(f'"{column}" {_STORAGE[kind]}' for column, kind in ITEMS_LAYOUT)
        self.connection.execute(f'CREATE TABLE "{name}" ({definition})')
        rows = [(i, position, item) for position in table.list_columns for i, held in enumerate(table.items(position)) if held for item in held]
        self.connection.executemany(f'INSERT INTO "{name}" VALUES (?,?,?)', rows)
        self.connection.commit()
        self._items_loaded.add(table_id)

    def ensure_bands(self, table_id: str, position: int, bands: tuple[float, ...]) -> None:
        """A table's lines and, in its bands view (bands_table), each line whose number in the column at ``position``
        is in one of the stated ranges ``bands``: the line, the position, the ranges, the range it is in."""
        if (table_id, position, bands) in self._bands_loaded:
            return
        self.ensure(table_id)
        table: CatalogTable = self.catalog.table(table_id)
        name = bands_table(table_id)
        definition = ", ".join(f'"{column}" {_STORAGE[kind]}' for column, kind in BANDS_LAYOUT)
        self.connection.execute(f'CREATE TABLE IF NOT EXISTS "{name}" ({definition})')
        stated = bands_name(bands)
        rows = [(i, position, stated, band) for i, number in enumerate(table.numbers[position]) if (band := band_of(number, bands)) is not None]
        self.connection.executemany(f'INSERT INTO "{name}" VALUES (?,?,?,?)', rows)
        self.connection.commit()
        self._bands_loaded.add((table_id, position, bands))

    def _sheet_view(self, name: str, rows) -> None:
        """A view of the sheet itself, laid out as the melted view is (PEERS_LAYOUT), so its sheets name its columns as
        a melted view's (engine/tables.py StoreNames.PEERS): loaded once, its rows (an iterator) read only then."""
        if name in self._sheet_loaded:
            return
        definition = ", ".join(f'"{column}" {_STORAGE[kind]}' for column, kind in PEERS_LAYOUT)
        self.connection.execute(f'CREATE TABLE "{name}" ({definition})')
        self.connection.executemany(f'INSERT INTO "{name}" VALUES (?,?,?,?,?,?,?,?,?)', rows)
        self.connection.commit()
        self._sheet_loaded.add(name)

    def ensure_columns(self, table_id: str) -> None:
        """A table's lines and its own columns (columns_table): one row a column, its name and its place, in sheet
        order; no line, no cell."""
        self.ensure(table_id)
        table: CatalogTable = self.catalog.table(table_id)
        self._sheet_view(columns_table(table_id), ((None, None, None, None, None, column.name, None, None, column.position) for column in table.columns if column.col >= 0))

    def ensure_blanks(self, table_id: str) -> None:
        """A table's lines and the blank cells of its own columns (blanks_table): each line's cell whose fold is none,
        as IsBlank reads it, with the line's role, label and section; the cell itself holds nothing."""
        self.ensure(table_id)
        table: CatalogTable = self.catalog.table(table_id)
        own = [column for column in table.columns if column.col >= 0]
        self._sheet_view(blanks_table(table_id), ((i, line.role, table.label_folds[i], table.section_folds[i], table.section_paths[i], column.name, None, None, column.position)
                                                  for i, line in enumerate(table.lines) for column in own if table.folds[column.position][i] is None))

    def execute(self, sql: str) -> list[tuple]:
        return self.connection.execute(sql).fetchall()
