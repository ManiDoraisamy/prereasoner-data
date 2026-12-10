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
    """The catalog table a SQL table holds (sql_table's inverse)."""
    return sql_name[1:]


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


def peers_table(table_id: str) -> str:
    return f"_{table_id}_peers"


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


INTEGER, TEXT, REAL, DATE = "integer", "text", "real", "date"     # what a store column holds; a day is ISO text


LINE_LAYOUT = ((LINE, INTEGER), (ROLE, TEXT), (LABEL, TEXT), (LABEL_LENGTH, INTEGER), (SECTION_FOLD, TEXT), (SECTION_TEXT, TEXT), (SECTION_PATH, TEXT))
PEERS_LAYOUT = ((LINE, INTEGER), (ROLE, TEXT), (LABEL, TEXT), (SECTION_FOLD, TEXT), (SECTION_PATH, TEXT), (PEER_NAME, TEXT), (PEER_FOLD, TEXT), (PEER_NUMBER, REAL), ("position", INTEGER))
_STORED = re.compile(r"c(\d+)_[tfndw]")


def position_layout(table: CatalogTable, positions) -> list[tuple[str, str]]:
    """(name, kind) of the stored columns of ``positions`` (in their order): four each, and a prose column's words."""
    prose = set(table.prose_columns)
    columns = []
    for position in positions:
        columns.extend(((text_column(position), TEXT), (fold_column(position), TEXT), (number_column(position), REAL), (day_column(position), DATE)))
        if position in prose:
            columns.append((words_column(position), REAL))
    return columns


def _position_cells(table: CatalogTable, positions) -> list[list]:
    """Each line's cells in position_layout's order."""
    prose = set(table.prose_columns)
    words = {position: table.words(position) for position in positions if position in prose}
    rows = []
    for i in range(len(table.lines)):
        row = []
        for position in positions:
            row.extend((table.written[position][i], table.folds[position][i], table.numbers[position][i], table.days[position][i]))
            if position in words:
                row.append(words[position][i])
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
        self._peers_loaded: set[str] = set()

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

    def execute(self, sql: str) -> list[tuple]:
        return self.connection.execute(sql).fetchall()
