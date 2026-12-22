"""The request's SQLite tables for a catalog: one physical table per catalog table, loaded on first use, plus the melted view a peer rank reads.

They live on the request's one database (engine/prepared.py RequestDatabase.program_tables) beside the request's own tables, and every name
starts with an underscore, which no request table's canonical name does (engine/request_validation.canonical_table_name strips it): catalog
table t3 is the SQL table _t3. It holds, per line: _line (its order), _role, _label (fold) and _label_len, _section (fold), _section_text, _section_path (fold). Per column at position p: c{p}_t the cell as an answer prints it (as the sheet wrote it, CatalogTable.written), c{p}_f its fold, c{p}_n its number as the sheet's binary float, which SQLite computes natively for the candidates and both deterministic programs read as its
shortest decimal for a chosen one (ColumnSpec.binary_float), c{p}_d its ISO day. A blank is NULL in all four. A column of prose (CatalogTable.prose_columns) also holds c{p}_w, its cell's number of words. _t3_peers holds one row per line and column: _line, _role, _label, _section, _name, _f, _n. "_one" is the one row
a calculation selects from. Identifiers are ours, so nothing a sheet writes reaches SQL except as a bound value or a typed literal.

A position's columns are stored once a query reads them (``stored_positions``; RequestTables.ensure), so a table of any width fits: SQLite
holds at most 2,000 columns in a table, four of them a position, and a table the request's links connect can reach more (the census
workbook's tab of flows, four keys into a table of 119 columns: 500 positions).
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
    """A store column as the request names it: the table by its tab, a column a position stores (text_column,
    fold_column, number_column, day_column, words_column) by its header, as the request's own schema names them; any
    other (a table no catalog table stores, a line's role or label) as it is."""
    held = catalog.by_id.get(table_id_of(sql_name)) if sql_name.startswith("_") else None
    if held is None:
        return sql_name, column
    position = position_of(column)
    return held.tab, held.column_name(position) if position is not None and position < len(held.table.columns) else column


def position_of(column: str) -> int | None:
    """The position whose stored column ``column`` is (text_column, fold_column, number_column, day_column,
    words_column), or None for a line's own column (_role, _label, ...)."""
    stored = _STORED.fullmatch(column)
    return int(stored.group(1)) if stored else None


def words_column(position: int) -> str:
    """A prose column's number of words per line (CatalogTable.prose_columns): stored only for those columns."""
    return f"c{position}_w"


def characters_column(position: int) -> str:
    """A prose column's number of characters per line (CatalogTable.character_counts): lists aside, stored only for those columns."""
    return f"c{position}_c"


def peers_table(table_id: str) -> str:
    return f"_{table_id}_peers"


def peers_of(sql_name: str) -> str | None:
    """The catalog table whose cells a melted view (peers_table) holds, else None."""
    held = sql_name[1:-len("_peers")] if sql_name.startswith("_") and sql_name.endswith("_peers") else None
    return held if held and trail_of(f"_{held}") is None else None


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
_STORED = re.compile(r"c(\d+)_[tfndwc]")


def position_layout(table: CatalogTable, positions) -> list[tuple[str, str]]:
    """(name, kind) of the stored columns of ``positions`` (in their order): four each, and a prose column's words and,
    a list aside, its characters."""
    prose, characters = set(table.prose_columns), set(table.character_counts)
    columns = []
    for position in positions:
        columns.extend(((text_column(position), TEXT), (fold_column(position), TEXT), (number_column(position), REAL), (day_column(position), DATE)))
        if position in prose:
            columns.append((words_column(position), REAL))
        if position in characters:
            columns.append((characters_column(position), REAL))
    return columns


def _position_cells(table: CatalogTable, positions) -> list[list]:
    """Each line's cells in position_layout's order."""
    prose = set(table.prose_columns)
    words = {position: table.words(position) for position in positions if position in prose}
    characters = {position: table.characters(position) for position in positions if position in table.character_counts}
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
        self._sides: dict[tuple[str, str], set[int]] = {}     # a trail side (table, part) -> the positions it shows
        self._peers_loaded: set[str] = set()
        self._items_loaded: set[str] = set()
        self._bands_loaded: set[tuple] = set()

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
        """Every store table ``query`` reads, with the positions it reads."""
        for table_id, positions in stored_positions(query, self.catalog).items():
            self.ensure(table_id, positions)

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
            layout = position_layout(table, [position for position in positions if position not in keys and position not in restated])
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

    def execute(self, sql: str) -> list[tuple]:
        return self.connection.execute(sql).fetchall()
