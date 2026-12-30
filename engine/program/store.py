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
(0 to 23), once a query reads it (RequestTables.ensure_hours): a part of the day compares it and the hour groups group by it; and
any column of days c{p}_m, its cell's day and time of day (RequestTables.ensure_moments), which the time between two dates is worked out of.
A column of days or of numbers also holds c{p}_g_<grain>, its line's group under a grain no column lists (group_column: its quarter, its
range of ten), once a query groups by it (RequestTables.ensure_groups). A column of texts holds c{p}_s, its cell as its words, once a
query keeps lines by a text that stands in it as words of its own (RequestTables.ensure_spaced).

Two views of the sheet itself, laid out as _t3_peers is, are loaded once a query reads them: _t3_columns holds one row per own
column of the table (columns_table), and _t3_blanks one row per blank cell of an own column on a line (blanks_table).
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


def key_column(position: int) -> str:
    """On the side of a table (trail_table), the key of the line that a column of the table's own reaches in the same
    table (Catalog.keys_again): the number of the one a rep reports to, beside the rep's own "reports to". And the key of
    a table reached on through another's, for which no column stands (Catalog.passes_on)."""
    return f"c{position}_k"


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


def spaced_column(position: int) -> str:
    """A text column's cell as its words per line (semantics.spaced: " crazy in love again "), NULL where it is blank.
    Stored once a query reads it (RequestTables.ensure_spaced): "how many titles have the word love in them" had the
    letters alone to search, and counted "The Glove Maker" (2026-12-25)."""
    return f"c{position}_s"


def is_spaced(column: str) -> bool:
    """Whether a store column holds a text column's cells as their words (spaced_column)."""
    return _SPACED.fullmatch(column) is not None


def moment_column(position: int) -> str:
    """A date column's moment per line, its day and the time of day its cell writes, as ISO text to the second
    ("2023-01-05 17:23:45"; a day alone its start), NULL where the cell holds no day. Stored once a query reads the time
    between two such columns (RequestTables.ensure_moments): "how many trips took more than an hour" had days alone to
    subtract (2026-12-24)."""
    return f"c{position}_m"


# a grain's spelling as a part of a name: "width:0.5" is "width_of_0p5", "ranges:0..18|18..30" "ranges_of_0_to_18_or_18_to_30"
_GRAIN_MARKS = (("|", "_or_"), ("..", "_to_"), (".", "p"), ("-", "m"), ("<", "x"), ("%", "q"), (":", "h"))


def group_column(position: int, grain: str) -> str:
    """A column's group per line under a grain no column lists (names.GROUP_GRAINS; CatalogTable.groups), as its label,
    NULL where the cell is in none. Stored once a query groups by it (RequestTables.ensure_groups): "which quarter had
    the highest total amount" had no column to group by (2026-12-25). Of ranges put on the column's own scale, its own."""
    kind, _, spelled = grain.partition("=")[0].partition(":")
    for mark, word in _GRAIN_MARKS:
        spelled = spelled.replace(mark, word)
    return f"c{position}_g_{kind}" + (f"_of_{spelled}" if spelled else "")


def group_grain(column: str) -> str | None:
    """The grain a group column (group_column) is of, else None."""
    held = _GROUPED.fullmatch(column)
    if held is None:
        return None
    kind, _, spelled = held.group(2).partition("_of_")
    for mark, word in _GRAIN_MARKS:
        spelled = spelled.replace(word, mark)
    return f"{kind}:{spelled}" if spelled else kind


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


LOOKUP, RATES, FIGURES, READ, GROUPED = "lookup", "rates", "figures", "read", "groups"
_TRAIL = re.compile(r"_([a-z]\d+)_(lookup|rates|figures|read|groups|[a-z]\d+)")
_RATE = re.compile(r"c(\d+)_(rate|day)")
_FIGURE = re.compile(r"c(\d+)_(now|was)")


def trail_table(table_id: str, part: str) -> str:
    """A side of store table ``table_id`` that a decided reading's trail joins (engine/program/lowering.py trail): its
    ``lookup`` (a view of the columns the request's links reach in the knowledgebase), a catalog table's id (a view of
    the columns a key holds from that table), its ``read`` (a view of the columns the engine reads out of the upload's
    cells: Catalog.read_out), its ``rates`` (each converted column's rate and the rate's day), its ``groups`` (the group each
    line's value is in under a grain no column lists: group_column) or, of a table laid out by change, its ``figures`` (the
    two figures each change is computed from)."""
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


def now_column(position: int) -> str:
    """Each line's own figure, of the two the change at ``position`` is computed from, in its trail's figures table."""
    return f"c{position}_now"


def was_column(position: int) -> str:
    """The one before it, which the change is taken from."""
    return f"c{position}_was"


def figure_of(column: str) -> tuple[int, str] | None:
    """(the change's position, "now" or "was") of a figures table's column, else None."""
    match = _FIGURE.fullmatch(column)
    return (int(match.group(1)), match.group(2)) if match else None


def items_table(table_id: str, position: int) -> str:
    """The items of a table's list column at ``position``: one row an item of a cell (CatalogTable.items), beside its line."""
    return f"_{table_id}_items_{position}"


_ITEMS = re.compile(r"_([a-z]\d+)_items_(\d+)")


def items_of(sql_name: str) -> tuple[str, int] | None:
    """(catalog table id, position of the list column) of an items_table name, else None."""
    match = _ITEMS.fullmatch(sql_name)
    return (match.group(1), int(match.group(2))) if match else None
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


INTEGER, TEXT, REAL, DATE = "integer", "text", "real", "date"     # what a store column holds; a day is ISO text


LINE_LAYOUT = ((LINE, INTEGER), (ROLE, TEXT), (LABEL, TEXT), (LABEL_LENGTH, INTEGER), (SECTION_FOLD, TEXT), (SECTION_TEXT, TEXT), (SECTION_PATH, TEXT))
PEERS_LAYOUT = ((LINE, INTEGER), (ROLE, TEXT), (LABEL, TEXT), (SECTION_FOLD, TEXT), (SECTION_PATH, TEXT), (PEER_NAME, TEXT), (PEER_FOLD, TEXT), (PEER_NUMBER, REAL), (POSITION, INTEGER))
ITEMS_LAYOUT = ((LINE, INTEGER), (ITEM, TEXT))
_STORED = re.compile(r"c(\d+)_(?:[tfndwchkms]|g_\w+)")
_MEASURED = re.compile(r"c(\d+)_[cw]")
_TIMED = re.compile(r"c(\d+)_h")
_MOMENTS = re.compile(r"c(\d+)_m")
_SPACED = re.compile(r"c(\d+)_s")
_GROUPED = re.compile(r"c(\d+)_g_(\w+)")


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
            row.extend((table.unread.get(position, table.written[position])[i], table.folds[position][i], table.numbers[position][i], table.days[position][i]))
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


def timed_positions(query, catalog: Catalog, named: re.Pattern = _TIMED) -> dict[str, set[int]]:
    """{catalog table id -> the positions whose hour column ``query`` reads}: the time columns it keeps lines by a part
    of the day of, or groups by the hour of; by ``named``, those whose moments it reads (_MOMENTS): the date columns it
    works the time between out of; or those whose cells it reads as their words (_SPACED)."""
    out: dict[str, set[int]] = {}
    for ref in column_refs(query):
        table_id = table_id_of(ref.table) if ref.table.startswith("_") else None
        stored = named.fullmatch(ref.name)
        if stored and table_id in catalog.by_id:
            out.setdefault(table_id, set()).add(int(stored.group(1)))
    return out


def grouped_positions(query, catalog: Catalog) -> dict[str, set[tuple[int, str]]]:
    """{catalog table id -> the positions whose group columns ``query`` reads, each with its grain}."""
    out: dict[str, set[tuple[int, str]]] = {}
    for ref in column_refs(query):
        table_id = table_id_of(ref.table) if ref.table.startswith("_") else None
        grain = group_grain(ref.name)
        if grain is not None and table_id in catalog.by_id:
            out.setdefault(table_id, set()).add((position_of(ref.name), grain))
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
        self._moments: dict[str, set[int]] = {}   # a loaded table -> the date positions whose moments a query read (ensure_moments)
        self._spaced: dict[str, set[int]] = {}    # a loaded table -> the text positions a query read the words of (ensure_spaced)
        self._groups: dict[str, set[tuple[int, str]]] = {}     # a loaded table -> the positions a query grouped by a grain no column lists, each with it (ensure_groups)
        self._sides: dict[tuple[str, str], set[int]] = {}     # a trail side (table, part) -> the positions it shows
        self._peers_loaded: set[str] = set()
        self._items_loaded: set[str] = set()
        self._sheet_loaded: set[str] = set()     # each view of the sheet itself loaded (columns_table, blanks_table)
        self._figures_loaded: set[str] = set()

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
        for table_id, positions in timed_positions(query, self.catalog, _MOMENTS).items():
            self.ensure_moments(table_id, positions)
        for table_id, positions in timed_positions(query, self.catalog, _SPACED).items():
            self.ensure_spaced(table_id, positions)
        for table_id, grouped in grouped_positions(query, self.catalog).items():
            self.ensure_groups(table_id, grouped)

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

    def ensure_moments(self, table_id: str, positions) -> None:
        """The moment column (moment_column) of the date ``positions`` a query reads: added to the table and filled line
        by line, once, as an hour column is."""
        table = self.catalog.table(table_id)
        held = self._moments.setdefault(table_id, set())
        missing = sorted(set(positions) - held)
        if not missing:
            return
        self.ensure(table_id, missing)
        name = sql_table(table_id)
        for position in missing:
            column = moment_column(position)
            self.connection.execute(f'ALTER TABLE "{name}" ADD COLUMN "{column}" {_STORAGE[DATE]}')
            self.connection.executemany(f'UPDATE "{name}" SET "{column}" = ? WHERE "{LINE}" = ?',
                                        ((moment, i) for i, moment in enumerate(table.stored_moments(position))))
        held.update(missing)
        self.connection.commit()

    def ensure_spaced(self, table_id: str, positions) -> None:
        """The column of a text column's words (spaced_column) for the ``positions`` a query reads: added to the table and
        filled line by line, once, as an hour column is."""
        table = self.catalog.table(table_id)
        held = self._spaced.setdefault(table_id, set())
        missing = sorted(set(positions) - held)
        if not missing:
            return
        self.ensure(table_id, missing)
        name = sql_table(table_id)
        for position in missing:
            column = spaced_column(position)
            self.connection.execute(f'ALTER TABLE "{name}" ADD COLUMN "{column}" {_STORAGE[TEXT]}')
            self.connection.executemany(f'UPDATE "{name}" SET "{column}" = ? WHERE "{LINE}" = ?', ((words, i) for i, words in enumerate(table.spaced(position))))
        held.update(missing)
        self.connection.commit()

    def ensure_groups(self, table_id: str, grouped) -> None:
        """The group columns (group_column) a query reads, ``grouped`` their positions each with its grain: added to the
        table and filled line by line, once, as an hour column is."""
        table = self.catalog.table(table_id)
        held = self._groups.setdefault(table_id, set())
        missing = sorted(set(grouped) - held)
        if not missing:
            return
        self.ensure(table_id, sorted({position for position, _grain in missing}))
        name = sql_table(table_id)
        for position, grain in missing:
            column = group_column(position, grain)
            self.connection.execute(f'ALTER TABLE "{name}" ADD COLUMN "{column}" {_STORAGE[TEXT]}')
            self.connection.executemany(f'UPDATE "{name}" SET "{column}" = ? WHERE "{LINE}" = ?', ((group, i) for i, group in enumerate(table.groups(position, grain))))
        held.update(missing)
        self.connection.commit()

    def ensure_group_side(self, table_id: str, grouped) -> None:
        """The side of a decided reading's trail that holds each line's groups (trail_table ``groups``): a view of the
        group columns every plan on this database asked of the table."""
        self.ensure_groups(table_id, grouped)
        name = trail_table(table_id, GROUPED)
        held = ", ".join(f'"{column}"' for column in sorted(group_column(position, grain) for position, grain in self._groups[table_id]))
        self.connection.execute(f'DROP VIEW IF EXISTS "{name}"')
        self.connection.execute(f'CREATE VIEW "{name}" AS SELECT "{LINE}", {held} FROM "{sql_table(table_id)}"')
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
        of each line (Catalog.parents, Catalog.passes_on), so a combined sheet shows both tables' keys, and an own column of the other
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
            # (that of one of its own that keys it again, beside the column: key_column)
            again = [position for position in positions if self.catalog.keys_again(table_id, position, part)]
            keys = [position for position in positions if position not in again and (self.catalog.parent(table_id, position) or (None,))[0] == part]
            # an own column of the other table that restates one of this table's (Catalog.restates): its cells, on
            # that table's side only
            restated = [position for position in positions if position not in keys and self.catalog.restates(table_id, position, part)]
            # the key of a table reached on through another's (Catalog.passes_on), by the key of this table's it is reached from
            passed = {position: self.catalog.passes_on(table_id, position, part) for position in positions
                      if part in self.catalog.by_id and position not in (*again, *keys, *restated) and self.catalog.owner(table_id, position)[0] != part}
            own = [position for position in positions if position not in keys and position not in restated and position not in passed]
            layout = position_layout(table, own, self._measured.get(table_id, ()))
            for held, column, kind in ((self._timed, hour_column, INTEGER), (self._moments, moment_column, DATE), (self._spaced, spaced_column, TEXT)):     # the hours, the moments and the words a query read of them
                layout += [(column(position), kind) for position in own if position in held.get(table_id, ())]
            layout += [(group_column(position, grain), TEXT) for position, grain in sorted(self._groups.get(table_id, ())) if position in own]
            columns = ", ".join(f'"{column}"' for column, _kind in layout)
            if part not in self.catalog.by_id:
                self.connection.execute(f'DROP VIEW IF EXISTS "{name}"')
                self.connection.execute(f'CREATE VIEW "{name}" AS SELECT "{LINE}", {columns} FROM "{sql_table(table_id)}"')
                continue
            rows = self.connection.execute(f'SELECT "{LINE}"{", " if columns else ""}{columns} FROM "{sql_table(table_id)}" ORDER BY "{LINE}"').fetchall()
            parents = [self.catalog.parent(table_id, key) for key in (*keys, *again)]
            written = [(self.catalog.table(other).written[at], lines) for other, at, lines in parents]
            for position in restated:
                key, at = self.catalog.restates(table_id, position, part)
                other, _key, lines = self.catalog.parents[(table_id, key)]
                written.append((self.catalog.table(other).written[at], lines))
            written += [(self.catalog.table(part).written[self.catalog.parents[chain[-1]][1]], self.catalog.lines_through(chain)) for chain in passed.values()]
            layout += [(name, TEXT) for name in (*map(text_column, keys), *map(key_column, again), *map(text_column, restated), *map(key_column, passed))]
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

    def ensure_figures(self, table_id: str) -> None:
        """The two figures of the upload each change of a table laid out by change is computed from, line by line
        (CatalogTable.steps): the side its rearranged sheet shows beside the changes, loaded once."""
        if table_id in self._figures_loaded:
            return
        table = self.catalog.table(table_id)
        columns = [column for position in sorted(table.steps) for column in (now_column(position), was_column(position))]
        name = trail_table(table_id, FIGURES)
        self.connection.execute(f'CREATE TABLE "{name}" ("{LINE}" INTEGER PRIMARY KEY, {", ".join(f"{chr(34)}{column}{chr(34)} TEXT" for column in columns)})')
        figures = [table.step_figures(position) for position in sorted(table.steps)]
        self.connection.executemany(f'INSERT INTO "{name}" VALUES ({",".join("?" * (1 + len(columns)))})',
                                    ([i, *(cell for held in figures for cell in held[i])] for i in range(len(table.lines))))
        self.connection.commit()
        self._figures_loaded.add(table_id)

    def ensure_items(self, table_id: str, position: int) -> None:
        """A table's lines and the items of its list column at ``position`` (items_table): a line, an item; a line holds an
        item as often as its cell lists it."""
        name = items_table(table_id, position)
        if name in self._items_loaded:
            return
        self.ensure(table_id)
        table: CatalogTable = self.catalog.table(table_id)
        definition = ", ".join(f'"{column}" {_STORAGE[kind]}' for column, kind in ITEMS_LAYOUT)
        self.connection.execute(f'CREATE TABLE "{name}" ({definition})')
        self.connection.executemany(f'INSERT INTO "{name}" VALUES (?,?)', [(i, item) for i, held in enumerate(table.items(position)) if held for item in held])
        self.connection.commit()
        self._items_loaded.add(name)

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
