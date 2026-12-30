"""Prepared sheets and the request database: every question runs on one private SQLite database.

A question used to run on PostgreSQL: each conversation had a schema there holding its uploaded tables and the
bridges that matched their cells to knowledgebase entities, rebuilt and re-checked by every question, behind a
per-conversation lock. A question cost about 67 statements (0.87 s of 7.5 s, 2026-10-27), and typing and matching
the same cells again cost more. Now:

* ``RequestDatabase`` is the request's private SQLite database. ``main`` holds the request's tables as the planner
  types them, the own-data path's tables of the request's workbook (engine/program/store.py, under names no request
  table takes), the request's words (input_words: each distinct text cell and its vector once read), each joined
  column's mapping (one table per column and kind, listed in _mappings: a cell's knowledgebase entity, or its parent cell in
  another request table); ``knowledgebase`` holds the part of the knowledgebase the request can reach. The own-data
  path's verification of its candidates, the decomposition probe, the deterministic plan, the conversion's freshness
  check and the resolution slides all read it.
  Nothing else writes it, so no question waits for another.
* ``prepared_workbook`` is the own-data path's preparation of the request's workbook (engine/program/answer.py
  prepare: the sheet compile, its text dates typed by one Decisions call, the decoder and the stock reading's
  targets), once per workbook content and kept in the process. The stock reading's vectors of a synced table's targets
  (engine/program/stock.py) are encoded in the background after the sync and kept in ``chat.prepared_table`` under
  their own key (``keep_sheet_vectors``): they depend on the table's content and the stock model alone, so a
  knowledgebase refresh keeps them, and a question on any instance reads them before its reading
  (``hold_sheet_vectors``) rather than encoding thousands of cells within its deadline. A question that finds none
  kept at this version (a sheet opened again without a sync, a record of an older format) keeps them in the
  background beside its reading (``keep_vectors_in_background``). A record one instance is computing is claimed
  (``claim``): a question on another instance waits for it rather than computing it beside it.
* ``TablePreparation`` is what one table needs from the knowledgebase, computed once per version of the table:
  its column routes and typing evidence, every candidate entity of each distinct cell of a routed column (a cell
  can name several Parises, and the country a question names chooses among them), the entity type and matches of
  a column of non-geographic entities, and the knowledgebase rows and labels those reach. It is computed in the
  background when a client syncs its sheets, else by the first question, kept in ``chat.prepared_table`` and cached
  in the process.
* ``Knowledge`` is the instance's view of the shared knowledgebase: the base image (the small tables whole, the
  column catalog, the maintenance schedule, the labels of countries, continents and states), exact-name lookups of a
  question's words, and the exchange rates a conversion reads.

What stays on PostgreSQL at question time: conversation records, saved references, exact-name lookups of new
question words (cached), exchange rates for a conversion (cached), and labels missing from the image.
"""
from __future__ import annotations

import functools
import hashlib
import json
import pickle  # nosec B403 - a stored workbook is read back only into the engine's own classes (_WorkbookUnpickler)
import re
import sqlite3
import threading
import time
import uuid
import weakref
import zlib
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import numpy as np

from engine import request_timing
from engine.compute import background
from engine.numeric import canonical_decimal, register_sqlite_decimal, sqlite_numeric
from engine.request_validation import MAX_UPLOAD_CELLS

# The preparation's own format. Raise it whenever what a preparation holds, or how it is computed, changes: a
# stored preparation of another format is computed again.
PREPARATION_FORMAT = 3
# The knowledgebase tables every request database holds whole: a few hundred rows each.
WHOLE_TABLES = ("country", "Countries", "States", "u_s_state", "Elements", "Continents", "schedule", "types")
# The knowledgebase tables whose rows arrive with a table's preparation (the entities its cells name) or a
# question's conversion (the rates of its dates). They exist in every request database, empty until then.
REACHED_TABLES = ("city", "Cities", "exchange_rate")
# The knowledgebase's friendly views over its tables, as the world registry names them.
VIEWS = {"Cities in the World": "Cities", "Countries in the World": "Countries", "States in the World": "States",
         "Elements in the World": "Elements", "Continents in the World": "Continents"}
# How long the world's version is trusted before it is read again: the knowledgebase refreshes daily.
VERSION_SECONDS = 60.0
# In-process caches, by size: prepared tables and exchange rates are kept until these many bytes are held.
PREPARATION_CACHE_BYTES = 256 * 1024 * 1024
RATES_CACHE_BYTES = 64 * 1024 * 1024
NAMES_CACHE_ENTRIES = 200_000
# Preparations kept per conversation in chat.prepared_table: its sheets, saved references and their versions, and the
# stock reading's vectors of each sheet (keep_sheet_vectors).
STORED_PER_CONVERSATION = 64
# The request database's table of the request's distinct text cells and their bge-m3 vectors (RequestDatabase.hold_words,
# word_vectors): engine/relations.py reads keys between the request's tables by meaning through it.
INPUT_WORDS = "input_words"
INPUT_WORDS_SOURCE = "input_words_source"     # the one vector source (engine/program/stock.py vector_identity) input_words' vectors are of
# A joined column's mapping: one table per column and kind, "<source table>_<column>-<target table>_<column>" (mapping_name),
# each listed in the _mappings catalog (RequestDatabase.replace_mapping). A column of the request's tables mapped into
# the knowledgebase holds each cell's entity (engine/knowledge_bridges.py); a key into another request table holds each
# cell's parent cell (engine/relations.py key_mapping).
MAPPINGS = "_mappings"
MAPPING_KNOWLEDGEBASE, MAPPING_TABLE = "knowledgebase", "table"
MAPPING_COLUMNS = {MAPPING_KNOWLEDGEBASE: ("value", "world_type", "world_key", "country", "world_qid", "entity_qid", "context"),
                   MAPPING_TABLE: ("value", "target")}


def mapping_name(source_table, source_column, target_table, target_column) -> str:
    """The mapping of ``source_table``'s ``source_column`` into ``target_table``'s ``target_column``: Orders_Product-Product_Name,
    Orders_City-city_qid (a name SQL double-quotes)."""
    return f"{source_table}_{source_column}-{target_table}_{target_column}"
# The stored form of a table's stock-reading vectors. Raise it whenever what the record holds changes. 2: each text's
# vector computed at its bucket's fixed shape (engine/named/backbone.py), the text's alone.
VECTORS_FORMAT = 2
# A record one process is computing is claimed across the instances (``claim``): a PostgreSQL session advisory lock in
# the two-key space, CLAIM_CLASS its first key (apart from the transaction locks engine/conversations.py takes by
# hashtext alone). A process that finds another's claim waits for it, at most CLAIM_WAIT_MOST seconds or what is left of
# its request's budget, rather than computing the same record beside it.
CLAIM_CLASS = 0x5052
CLAIM_WAIT_MOST = 600.0
# How many SQLite VM steps run between two checks of the request's deadline.
DEADLINE_STEPS = 20_000


def arm_deadline(connection) -> None:
    """Any statement on ``connection`` ends once the request's deadline passes (it was the PostgreSQL statement
    timeout). The request database arms it when it opens; a caller that sets a handler of its own for one statement
    (the retry's written query, engine/retry.py) arms it again after, since a connection holds one handler: until
    2026-11-28 the retry's query left the request's database with none."""
    from engine.request_deadline import expired
    connection.set_progress_handler(lambda: int(expired()), DEADLINE_STEPS)
# Prepared workbooks (``prepared_workbook``) and their connected forms (``connected_workbook``) are kept until they hold
# these many cells: a prepared workbook holds its catalog, the decoder's indexes and the stock reading's targets, several
# times the cells' own size. Twice the cells an upload may hold (2,000,000 while the limit is 1,000,000), so two
# workbooks at the limit are kept: held as a number of its own, a limit raised past it left the workbook prepared again
# by every request that read it (DataBench test's 079_Coffee, 2,236,740 cells, with the limit alone raised to 2,500,000:
# 105 s and 103 s for two requests on the workstation, 2026-12-22). What is let go when they are passed: ``_let_go``.
WORKBOOK_CACHE_CELLS = 2 * MAX_UPLOAD_CELLS
# The connected forms of its workbook one request reads (engine/tables.py TableQuery.workbook): the one its links
# connect, and that one with its money columns in the currency the question asks for. The workbook a request is reading
# keeps these many beside its own preparation, whatever the cache holds (``_let_go``).
REQUEST_FORMS = 2
# A workbook past these many cells is prepared, and its record written, one at a time in a process (``_one_large``). One
# such preparation with the writing of its record peaks about 1.2 GiB a million cells: two workbooks of DataBench test's
# 079_Coffee's size (2,236,740 cells) prepared at once peaked 5.24 GiB above the process's level, one alone 2.6 GiB (the
# workstation, 2026-12-22), and an instance holds 8 GiB. Two workbooks of up to 1,000,000 cells, the upload's limit
# until then, are what an instance was released holding at once: a workbook within them waits for nothing.
LARGE_WORKBOOK_CELLS = 1_000_000
# A served request's prepared workbook is kept in chat.prepared_table too, so a question on another instance reads it
# rather than compiling the workbook again: the browser's sync and the chat's question reach the engine by different
# routes that no affinity cookie joins, and the 12,165-row childcare file's first question compiled and prepared it on
# its own instance (12.8 s and 3.7 s, release gate of 29b597f5, 2026-12-12) while the sync's instance held it. It is
# the preparation itself, pickled (35 MB, 6.5 MB compressed, read back in 0.5 s on the workstation), read back only into
# the classes of the sheet compiler and the Decisions path (_WorkbookUnpickler) and only by the code that wrote it: its
# version names every engine source file and the runtime bundle (workbook_version). Raise WORKBOOK_FORMAT when the
# record's form changes; a record past WORKBOOK_RECORD_MOST bytes is not kept. A workbook of fewer than
# WORKBOOK_STORED_CELLS cells is compiled where it is asked for: about 60 microseconds a cell on Cloud Run (the childcare
# file's 206,805 cells in 12.8 s), so under a second, about what reading, claiming and storing its record would cost.
WORKBOOK_FORMAT = 1
WORKBOOK_RECORD_MOST = 64 * 1024 * 1024
WORKBOOK_STORED_CELLS = 20_000

# PostgreSQL column types as the request database stores them. A numeric is canonical decimal text, ordered by
# the decimal collation and computed by the decimal functions (engine.numeric); a double precision stays a binary
# float, which both deterministic programs read as its shortest decimal; dates and timestamps are ISO text.
_STORAGE = {
    "text": "TEXT", "character varying": "TEXT", "character": "TEXT", "uuid": "TEXT",
    "smallint": "INTEGER", "integer": "INTEGER", "bigint": "INTEGER", "boolean": "INTEGER",
    "numeric": "TEXT COLLATE decimal", "double precision": "REAL", "real": "REAL",
    "date": "TEXT", "timestamp with time zone": "TEXT", "timestamp without time zone": "TEXT",
    "json": "TEXT", "jsonb": "TEXT",
}


def _q(name):
    return '"' + str(name).replace('"', '""') + '"'


# ---------------------------------------------------------------------------------------------------------------
# The SQL functions every request database has
# ---------------------------------------------------------------------------------------------------------------

def _lower(value):
    """SQL lower() over every alphabet. SQLite's own folds only ASCII, so 'ÉCOLE' never matched 'école'; Python's
    folds as PostgreSQL's lower() did, and as the Python program's LOWER does."""
    if value is None:
        return None
    return (value if isinstance(value, str) else str(value)).lower()


def _upper(value):
    if value is None:
        return None
    return (value if isinstance(value, str) else str(value)).upper()


def _regexp_matches(value, pattern):
    """Whether text contains a match of ``pattern``, ignoring case: PostgreSQL's ``~*``. ``\\y`` is its word
    boundary."""
    if value is None or pattern is None:
        return None
    return int(re.search(str(pattern).replace("\\y", "\\b"), str(value), re.IGNORECASE) is not None)


def _vector_distance(left, right):
    """The cosine distance of two float32 vectors stored as blobs: pgvector's ``<=>``."""
    if left is None or right is None:
        return None
    a = np.frombuffer(left, dtype=np.float32)
    b = np.frombuffer(right, dtype=np.float32)
    denominator = float(np.linalg.norm(a) * np.linalg.norm(b))
    return 1.0 - (float(a @ b) / denominator if denominator > 0 else 0.0)


def register_functions(connection):
    """Install the functions the planner's SQL and the deterministic programs use on a SQLite connection."""
    register_sqlite_decimal(connection)
    connection.create_function("lower", 1, _lower, deterministic=True)
    connection.create_function("upper", 1, _upper, deterministic=True)
    connection.create_function("regexp_matches", 2, _regexp_matches, deterministic=True)
    connection.create_function("vector_distance", 2, _vector_distance, deterministic=True)


def connect():
    """A new in-memory SQLite database with the functions the planner's SQL and the deterministic programs use."""
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    register_functions(connection)
    return connection


class SharedConnection:
    """The request's database connection as SQLAlchemy's pool hands it out: closing it leaves it open for the rest
    of the request, which closes it."""

    __slots__ = ("_connection",)

    def __init__(self, connection):
        object.__setattr__(self, "_connection", connection)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_connection"), name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_connection"), name, value)

    def close(self):
        pass


def vector_blob(vector):
    return np.asarray(vector, dtype=np.float32).tobytes()


def stored_value(value):
    """A PostgreSQL value as the request database stores it (see _STORAGE)."""
    if value is None or isinstance(value, (str, int, float, bytes)) and not isinstance(value, bool):
        return value
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, Decimal):
        return canonical_decimal(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


_NUMERIC = None


def decimal_cursor(connection):
    """A cursor that reads NUMERIC as Decimal: the process reads it as a wire value (engine.pg), and a stored
    decimal must keep every digit."""
    global _NUMERIC
    import psycopg2.extensions
    if _NUMERIC is None:
        _NUMERIC = psycopg2.extensions.new_type(
            (1700,), "PREPARED_NUMERIC", lambda value, _cursor: None if value is None else Decimal(value))
    cursor = connection.cursor()
    psycopg2.extensions.register_type(_NUMERIC, cursor)
    return cursor


def _create(connection, schema, table, columns):
    """Create ``schema``.``table`` with ``columns`` [(name, PostgreSQL type)] stored as _STORAGE says."""
    declarations = ", ".join(f"{_q(name)} {_STORAGE.get(data_type, 'TEXT')}" for name, data_type in columns
                             if data_type in _STORAGE)
    connection.execute(f"CREATE TABLE IF NOT EXISTS {_q(schema)}.{_q(table)} ({declarations})")


def _insert(connection, schema, table, columns, rows):
    if not rows:
        return
    placeholders = ",".join("?" * len(columns))
    connection.executemany(
        f"INSERT INTO {_q(schema)}.{_q(table)} ({', '.join(_q(c) for c in columns)}) VALUES ({placeholders})",
        ([stored_value(value) for value in row] for row in rows))


# ---------------------------------------------------------------------------------------------------------------
# The shared knowledgebase, as this instance reads it at question time
# ---------------------------------------------------------------------------------------------------------------

# The promoted bundle's artifacts a table's preparation reads (engine/kb_columns.py): the typed column head and the
# knowledgebase's word vectors, by their names' prefixes in weights_manifest.json.
PREPARATION_ARTIFACTS = ("kb_table_head.", "kb_words/")


def _model_identity():
    """The models a preparation depends on: the vector source, the stock model's pinned files (the manifest's
    base_models) and the pins of the artifacts a preparation reads (PREPARATION_ARTIFACTS). Not the whole manifest: a
    promoted mark formula or key head made every stored preparation another version's, and every existing
    conversation's first question after the release prepared its tables again (the 2 MB file's 70 s, 967137f0's
    release, 2026-12-12). The code's own changes move PREPARATION_FORMAT."""
    from engine.config import DATA_DIR
    try:
        manifest = json.loads((Path(DATA_DIR) / "weights_manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    from engine.program.stock import vector_name
    pinned = {"vectors": vector_name(), "base_models": manifest.get("base_models", {}),
              **{part: {name: entry for name, entry in (manifest.get(part) or {}).items()
                        if name.startswith(PREPARATION_ARTIFACTS)} for part in ("committed_artifacts", "files")}}
    return hashlib.sha256(json.dumps(pinned, sort_keys=True).encode("utf-8")).hexdigest() if manifest else ""


class Knowledge:
    """This instance's reads of the shared knowledgebase (see the module docstring)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._versions = None                  # (read at, (world version, entity version))
        self._base = None                      # the BaseImage of the current world version
        self._base_lock = threading.Lock()
        self._labels = OrderedDict()           # (entity version, qid) -> label or None
        self._rates = OrderedDict()            # (world version, columns, dates) -> rows
        self._rates_bytes = 0
        self._identity = None

    # ---- versions ----
    def identity(self):
        if self._identity is None:
            self._identity = _model_identity()
        return self._identity

    def versions(self):
        """(world version, entity version). The world version moves with any knowledgebase refresh, the daily
        exchange rates included; the entity version only with the tables entity matching reads, so a prepared
        table outlives a day's new rates. Both carry the model identity."""
        now = time.monotonic()
        with self._lock:
            if self._versions is not None and now - self._versions[0] < VERSION_SECONDS:
                return self._versions[1]
        from engine.pg import _pg
        connection = _pg()
        try:
            cursor = connection.cursor()
            cursor.execute("SELECT to_regclass('knowledgebase.schedule')")
            if cursor.fetchone()[0] is None:
                world = entity = ""
            else:
                cursor.execute(
                    "SELECT COALESCE(max(last_refreshed_at)::text, ''), "
                    "COALESCE(max(last_refreshed_at) FILTER (WHERE table_name <> 'exchange_rate')::text, '') "
                    'FROM knowledgebase."schedule"')
                world, entity = cursor.fetchone()
        finally:
            connection.close()
        identity = self.identity()
        versions = (f"{world}|{identity}", f"{entity}|{identity}")
        with self._lock:
            self._versions = (now, versions)
        return versions

    # ---- the base image ----
    def base(self):
        """The BaseImage of the current world version, built once per version (one build at a time)."""
        world, _entity = self.versions()
        base = self._base
        if base is not None and base.version == world:
            return base
        with self._base_lock:
            base = self._base
            if base is None or base.version != world:
                with request_timing.span("prepare_base"):
                    base = self._base = BaseImage.build(world)
        return base

    # ---- labels ----
    def labels(self, qids, database=None):
        """qid -> label for ``qids``: the request database's labels (the base image's and its tables'
        preparations'), then PostgreSQL for the rest, cached (engine.entities.EntityQuery._qid_labels)."""
        qids = sorted({q for q in qids if q})
        out = {}
        if database is not None:
            out.update(database.labels(qids))
        missing = [q for q in qids if q not in out]
        if not missing:
            return out
        _world, entity = self.versions()
        unknown = []
        with self._lock:
            for qid in missing:
                if (entity, qid) in self._labels:
                    label = self._labels[(entity, qid)]
                    if label is not None:
                        out[qid] = label
                else:
                    unknown.append(qid)
        if unknown:
            fetched = read_labels(unknown)
            with self._lock:
                for qid in unknown:
                    self._labels[(entity, qid)] = fetched.get(qid)
                while len(self._labels) > NAMES_CACHE_ENTRIES:
                    self._labels.popitem(last=False)
            out.update(fetched)
        return out

    # ---- exchange rates ----
    def exchange_rates(self, columns, dates):
        """The exchange_rate rows of ``dates`` (ISO days) with ``columns`` beside the currency and the day, read
        once per world version and kept by size."""
        world, _entity = self.versions()
        known = {name for name, _type in self.base().catalog.get("exchange_rate", ())}
        selected = tuple(sorted(name for name in set(columns) if name in known))
        key = (world, selected, tuple(sorted(dates)))
        with self._lock:
            hit = self._rates.get(key)
            if hit is not None:
                self._rates.move_to_end(key)
                return hit
        from engine.pg import _pg
        connection = _pg()
        try:
            cursor = decimal_cursor(connection)
            cursor.execute(
                "SELECT currency_code, date" + "".join(", " + _q(name) for name in selected)
                + ' FROM knowledgebase."exchange_rate" WHERE date = ANY(%s::date[]) ORDER BY date, currency_code',
                (list(key[2]),))
            rows = ("currency_code", "date") + selected, [tuple(row) for row in cursor.fetchall()]
        finally:
            connection.close()
        size = 64 * len(rows[1]) * (2 + len(selected))
        with self._lock:
            self._rates[key] = rows
            self._rates_bytes += size
            while self._rates_bytes > RATES_CACHE_BYTES and len(self._rates) > 1:
                _key, (columns_, old) = self._rates.popitem(last=False)
                self._rates_bytes -= 64 * len(old) * len(columns_)
        return rows


_KNOWLEDGE = Knowledge()


def knowledge():
    """The instance's one Knowledge."""
    return _KNOWLEDGE


def read_labels(qids):
    """qid -> label from PostgreSQL: the qid's primary name, then the name its source record gives itself, then the
    earliest (the one rule every trail and answer shows a knowledgebase entity by, 2026-10-02)."""
    from engine.pg import _pg
    qids = sorted({q for q in qids if q})
    if not qids:
        return {}
    connection = _pg()
    try:
        cursor = connection.cursor()
        cursor.execute(
            'SELECT DISTINCT ON (qid) qid, canonical FROM knowledgebase."words" '
            'WHERE qid = ANY(%s) AND canonical IS NOT NULL '
            "ORDER BY qid, is_primary IS TRUE DESC, canonical = props->>'name' IS TRUE DESC, id", (qids,))
        return dict(cursor.fetchall())
    finally:
        connection.close()


class BaseImage:
    """The knowledgebase tables every request database starts from, as one serialized SQLite database, with the
    column catalog of every knowledgebase table."""

    def __init__(self, version, image, catalog):
        self.version = version
        self.image = image                  # bytes of the serialized database
        self.catalog = catalog              # table -> ((column, PostgreSQL type), ...) in column order

    @classmethod
    def build(cls, version):
        from engine.pg import _pg
        connection = _pg()
        try:
            cursor = decimal_cursor(connection)
            cursor.execute("SELECT table_name, column_name, data_type FROM information_schema.columns "
                           "WHERE table_schema = 'knowledgebase' ORDER BY table_name, ordinal_position")
            catalog = {}
            for table, column, data_type in cursor.fetchall():
                catalog.setdefault(table, []).append((column, data_type))
            catalog = {table: tuple(columns) for table, columns in catalog.items()}
            database = sqlite3.connect(":memory:")
            register_sqlite_decimal(database)
            database.execute('CREATE TABLE "_catalog" ("table_name" TEXT, "column_name" TEXT, "data_type" TEXT, '
                             '"ordinal" INTEGER)')
            database.executemany('INSERT INTO "_catalog" VALUES (?, ?, ?, ?)',
                                 [(table, column, data_type, index)
                                  for table, columns in sorted(catalog.items())
                                  for index, (column, data_type) in enumerate(columns, 1)])
            for table in WHOLE_TABLES + REACHED_TABLES:
                columns = catalog.get(table)
                if not columns:
                    continue
                _create(database, "main", table, columns)
                if table in WHOLE_TABLES:
                    stored = [name for name, data_type in columns if data_type in _STORAGE]
                    cursor.execute(f"SELECT {', '.join(_q(name) for name in stored)} "
                                   f"FROM knowledgebase.{_q(table)}")
                    _insert(database, "main", table, stored, cursor.fetchall())
            for view, table in VIEWS.items():
                if table in catalog and view in catalog:
                    names = ", ".join(_q(name) for name, data_type in catalog[view] if data_type in _STORAGE)
                    database.execute(f"CREATE VIEW {_q(view)} AS SELECT {names} FROM {_q(table)}")
            cursor.execute(
                'SELECT DISTINCT ON (qid) qid, canonical FROM knowledgebase."words" '
                "WHERE type IN ('country', 'continent', 'state', 'element') AND qid IS NOT NULL "
                "AND canonical IS NOT NULL "
                "ORDER BY qid, is_primary IS TRUE DESC, canonical = props->>'name' IS TRUE DESC, id")
            database.execute('CREATE TABLE "_labels" ("qid" TEXT PRIMARY KEY, "label" TEXT)')
            database.executemany('INSERT INTO "_labels" VALUES (?, ?)', cursor.fetchall())
            database.commit()
            image = database.serialize()
            database.close()
        finally:
            connection.close()
        return cls(version, image, catalog)


# ---------------------------------------------------------------------------------------------------------------
# The request's links
# ---------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class PlaceLink:
    """A request table's column production routes to a place type (city, country, state), and its mapping (the name of
    its table in main): ``bridged`` when the mapping holds rows, ``cells`` the column's distinct cells and ``matched``
    those the mapping holds."""
    tab: str
    column: str
    position: int
    world_type: str | None
    mapping: str
    bridged: bool
    cells: int
    matched: int


@dataclass(frozen=True)
class EntityLink:
    """A request table's column of named entities (banks, hospitals), as its preparation types it: ``label`` the type,
    ``entity_table`` the knowledgebase table of that type, ``placed`` when the column is routed as a place (its mapping
    is then its place's), ``matched`` its cells the mapping holds, ``has_country`` when the entity table names each
    entity's country."""
    tab: str
    column: str
    position: int
    label: str
    entity_table: str
    mapping: str
    placed: bool
    bridged: bool
    matched: int
    has_country: bool


@dataclass(frozen=True)
class KeyLink:
    """A key of one request table into another, as production finds it (engine/tables.py ingest, engine/relations.py
    discover_fks and paired_keys), and its mapping: the name of the table in main that holds each of its cells' parent
    cell. ``beside``: the further columns of a key of several (a customer's region beside its id), each as its position
    and the other table's, a line's cells equal to its other line's."""
    tab: str
    column: str
    position: int
    other_tab: str
    other_column: str
    other_position: int
    mapping: str = ""
    beside: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class MoneyLink:
    """A request table's columns of numbers as amounts of money may be read of them: the column of its rows' currency
    codes (None without one), its first date column (None without one), the columns, the rate columns they can be read
    through (rate_to_usd, ...) and the as-of day a row with no date is converted on. Which of the columns are money, and
    in what currency, the sheet says once a question wants its answer in one (engine/program/connected.py links_on).
    ``sheet_rates``: the request's own rates, per target currency a request table names
    (a key from the currency column into a table with a rate_to_<code> column), each currency code with its rate as
    canonical decimal text; for that target the sheet's rates are read in place of the knowledgebase's. ``code``: the
    currency the conversation states the measures are in (engine/dataset_semantics.py), for a table with no
    currency-code column (``currency`` is then None)."""
    tab: str
    currency: int | None
    date: int | None
    measures: tuple[int, ...]
    rate_columns: tuple[str, ...]
    as_of: str
    sheet_rates: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = ()
    code: str = ""


@dataclass(frozen=True)
class RequestLinks:
    """What production connects for a request's tables (engine/knowledge_bridges.py request_links), each table named
    by its tab (its grid's name); ``columns`` each table's column names by position. The own-data path places them on
    its workbook (engine/program/connected.py)."""
    columns: dict = field(default_factory=dict)
    places: tuple[PlaceLink, ...] = ()
    entities: tuple[EntityLink, ...] = ()
    keys: tuple[KeyLink, ...] = ()
    money: tuple[MoneyLink, ...] = ()


def table_links(norm, fks, database) -> RequestLinks:
    """A request's links among its own tables: each table's columns and the keys between them, each side named by its
    tab: ``fks`` (engine/tables.py ingest's relationships, declared and found from the rows, which an equi-join reads),
    the keys engine/relations.py discover_fks finds that join only through their mapping (``mapped``) and the keys of two
    columns between tables none of those relates (paired_keys), and each table's keys into itself (own_keys: whose boss a
    person is). A column is one key's, the last of these: a found key
    stands beside a declared one only where the key head could not weigh the declared one (relate), and a second key took
    the first one's mapping and left it none to read, so no question was answered. Each key's mapping (engine/relations.py
    key_mapping), of its first column where it has two, is held on ``database`` (replace_mapping). The world layer adds
    what the tables reach in the knowledgebase (engine/knowledge_bridges.py request_links); a caller with no
    knowledgebase registers these alone (link_tables)."""
    from engine.relations import discover_fks, key_mapping, own_keys, paired_keys
    named = {}
    for table in norm:
        named.setdefault(table["name"], table)
    tab = {name: str(table["grid"]["name"]) for name, table in named.items()}
    keyed = {(fk.get("from_table"), fk.get("from_col")) for fk in fks}
    found = [*fks, *(fk for fk in discover_fks(norm) if fk["mapped"] and (fk["from_table"], fk["from_col"]) not in keyed)]
    placed = {}                                  # a table's column -> its key, as the columns of both tables
    found += paired_keys(norm, found)
    for fk in [*found, *own_keys(norm, found)]:
        source, target = named.get(fk.get("from_table")), named.get(fk.get("to_table"))
        columns, others = tuple(fk.get("from_cols") or (fk.get("from_col"),)), tuple(fk.get("to_cols") or (fk.get("to_col"),))
        if source is not None and target is not None and set(columns) <= set(source["columns"]) and set(others) <= set(target["columns"]):
            placed[(source["name"], columns[0])] = (source, columns, target, others)
    keys = []
    for source, columns, target, others in placed.values():
        mapping = database.replace_mapping(source["name"], columns[0], target["name"], others[0], MAPPING_TABLE,
                                           key_mapping(norm, {"from_table": source["name"], "from_col": columns[0],
                                                              "to_table": target["name"], "to_col": others[0]}))
        (position, *own), (parent, *theirs) = map(source["columns"].index, columns), map(target["columns"].index, others)
        keys.append(KeyLink(tab[source["name"]], columns[0], position, tab[target["name"]], others[0], parent, mapping,
                            tuple(zip(own, theirs))))
    return RequestLinks({tab[table["name"]]: tuple(table["columns"]) for table in norm}, keys=tuple(keys))


def link_tables(database, planner, explicit_fks=()) -> None:
    """Register the request's own links (table_links) on ``database`` for a caller with no knowledgebase (the Spider
    evaluator, a hermetic test): its tables connect by their keys as a served request's do, where
    engine/knowledge_bridges.py request_links adds the knowledgebase's places, entities and money."""
    database.link_with(lambda tables: table_links(*planner.ingest(tables, explicit_fks=explicit_fks or ()), database))


# ---------------------------------------------------------------------------------------------------------------
# The request database
# ---------------------------------------------------------------------------------------------------------------

_DATABASE: ContextVar = ContextVar("request_database", default=None)


class RequestDatabase:
    """The request's private SQLite database (see the module docstring). ``active_sheet`` is the tab the client has in
    view, as the request names it (a canonical table name), or None."""

    def __init__(self, base=None, active_sheet=None):
        self.connection = connect()
        self._base = base
        self.active_sheet = active_sheet
        self.whole = None                    # the whole question of a compound one, whose parts are read on this database (engine/knowledge.py)
        self._workbook = None                # (workbook identity, its preparation): the request's own (prepared_workbook)
        self._program = None                 # (workbook identity, the own-data path's tables on this database)
        self._answers = {}                   # (workbook identity, question) -> the own-data path's answer
        self._linker = None                  # the world layer's builder of the request's links (link_with)
        self._links = {}                     # workbook identity -> the request's links
        self._connected = {}                 # (workbook identity, currency) -> (identity, preparation) connected
        self._tables = {}                    # main table -> fingerprint of the rows loaded into it
        self._fingerprints = {}              # (table name, id(rows)) -> (rows, fingerprint) for this request
        self._prepared = {}                  # preparation key -> the preparation, its rows held
        self._held = {}                      # identity of a request table -> (its rows, its preparation)
        self._reached = {}                   # knowledgebase table -> qids of the rows it holds
        self._labels = {}                    # qid -> label from the preparations
        self._rates = (set(), set())         # (days, columns) the exchange_rate table holds
        self._words = False                  # input_words exists in main
        self.connection.execute("ATTACH DATABASE ':memory:' AS knowledgebase")
        if base is not None:
            self.connection.deserialize(base.image, name="knowledgebase")
        arm_deadline(self.connection)

    # ---- the request's tables ----
    def load(self, tablemap, sch):
        """The connection, holding every table of ``sch`` in ``main`` as the planner types it: a REAL column as
        canonical decimal text ordered by the decimal collation, an INTEGER one as integers, the rest as text. A
        table already loaded with the same rows is kept."""
        by_table = {}
        for column in sch:
            by_table.setdefault(column["table"], []).append(column)
        changed = False
        for name, columns in by_table.items():
            table = tablemap[name]
            fingerprint = self._fingerprint(name, columns, table)
            if self._tables.get(name) == fingerprint:
                continue
            with request_timing.span("load_tables"):
                self.connection.execute(f"DROP TABLE IF EXISTS main.{_q(name)}")
                declarations = []
                for column in columns:
                    storage = "TEXT COLLATE decimal" if column["affinity"] == "REAL" else column["affinity"]
                    declarations.append(f'{_q(column["name"])} {storage}')
                self.connection.execute(f"CREATE TABLE main.{_q(name)} (" + ", ".join(declarations) + ")")
                position = {column: index for index, column in enumerate(table["columns"])}
                fields = [(position.get(column["name"]), column["affinity"]) for column in columns]
                self.connection.executemany(
                    f"INSERT INTO main.{_q(name)} VALUES ({','.join('?' * len(columns))})",
                    ([_cell(row[index] if index is not None and index < len(row) else None, affinity)
                      for index, affinity in fields] for row in table["rows"]))
            self._tables[name] = fingerprint
            changed = True
        if changed:
            self.connection.commit()
        return self.connection

    def _fingerprint(self, name, columns, table):
        rows = table["rows"]
        key = (name, id(rows))
        hit = self._fingerprints.get(key)
        if hit is not None and hit[0] is rows:
            shape = hit[1]
        else:
            digest = hashlib.sha256(json.dumps(rows, default=str, ensure_ascii=False).encode("utf-8"))
            shape = digest.hexdigest()
            self._fingerprints[key] = (rows, shape)
        return (tuple((column["name"], column["affinity"]) for column in columns), tuple(table["columns"]), shape)

    def source_row_snapshots(self, tablemap):
        """Attest row order only for tables matching this database's loaded input.

        load() inserts those rows sequentially into an immutable private table;
        its unshadowed SQLite rowid therefore identifies the 1-based input row.
        Recompute the digest here rather than trusting a mutable caller cache.
        """
        snapshots = {}
        for name, table in tablemap.items():
            loaded = self._tables.get(name)
            if loaded is None:
                continue
            digest = hashlib.sha256(json.dumps(table["rows"], default=str, ensure_ascii=False).encode("utf-8")).hexdigest()
            if tuple(table["columns"]) != loaded[1] or digest != loaded[2]:
                raise ValueError("executed table no longer matches its input-order snapshot")
            snapshots[name] = {"columns": list(loaded[1]), "affinities": dict(loaded[0]),
                               "rows_sha256": digest, "row_count": len(table["rows"]),
                               "owner": "engine.prepared.RequestDatabase.load"}
        return snapshots

    # ---- the own-data path ----
    def program_tables(self, key, catalog):
        """The own-data path's tables of the workbook ``key`` (``prepared_workbook``) on this database, over its
        ``catalog`` (engine/program/store.py RequestTables), each loaded on first use. A request reads one workbook, in the
        one form its question needs (``whole``); an evaluator's questions share a database, and one that reads another form
        of the workbook (what another tab's rows come to) has its tables on a connection of its own."""
        from engine.program.store import RequestTables
        if self._program is None:
            self._program = (key, RequestTables(catalog, self.connection))
        elif self._program[0] != key:
            if self.served:
                raise ValueError("a request's database holds the program tables of one workbook")
            return RequestTables(catalog)
        return self._program[1]

    @property
    def served(self) -> bool:
        """A served request's database, which holds the knowledgebase's base image; an evaluator's or a test's scratch
        database holds none and reads nothing stored."""
        return self._base is not None

    def link_with(self, linker):
        """Have ``linker(tables)`` build the request's links (RequestLinks) when the own-data path first reads a
        workbook of the request. The world layer registers it for a served request (engine/knowledge_bridges.py
        link_request: its links hold what the tables reach in the knowledgebase, read beside the upload's own columns);
        a database with none (an evaluator's scratch database) reads its workbook unconnected."""
        self._linker = linker

    def links(self, key, tables):
        """The request's links for the workbook ``key`` of ``tables``, built once per request; None without a linker. The
        request's text cells are held in input_words first (``hold_words``)."""
        if self._linker is None:
            return None
        if key not in self._links:
            self.hold_words(tables)
            self._links[key] = self._linker(tables)
        return self._links[key]

    # ---- the request's words ----
    def _words_table(self):
        if not self._words:
            self.connection.execute(f'CREATE TABLE IF NOT EXISTS main.{_q(INPUT_WORDS)} ("text" TEXT PRIMARY KEY, "vector" BLOB)')
            self.connection.execute(f'CREATE TABLE IF NOT EXISTS main.{_q(INPUT_WORDS_SOURCE)} ("source" TEXT NOT NULL)')
            self._words = True

    def hold_words(self, tables):
        """Hold every distinct text cell of ``tables`` (a cell of a column not stored as numbers, trimmed) in input_words,
        its vector NULL until the request reads it by meaning (``word_vectors``)."""
        from engine.numeric import stored_as_numbers
        self._words_table()
        texts = set()
        for table in tables:
            rows = [row if isinstance(row, (list, tuple)) else [row.get(column) for column in table["columns"]] for row in table["rows"]]
            for position in range(len(table["columns"])):
                values = [row[position] if position < len(row) else None for row in rows]
                if not stored_as_numbers(values):
                    texts.update(text for value in values if value is not None for text in (str(value).strip(),) if text)
        self.connection.executemany(f'INSERT OR IGNORE INTO main.{_q(INPUT_WORDS)} ("text") VALUES (?)',
                                    ((text,) for text in sorted(texts)))
        self.connection.commit()

    def word_vectors(self, texts):
        """The unit vectors of ``texts`` (float32 rows, in order) from the deployment's source: those input_words holds,
        the rest encoded (WORD_ENCODER: the stock reader's) and held there. The vectors held are of the source
        input_words_source names (engine/program/stock.py vector_identity); a request database kept before the source
        changed (another model, width, task or cut) has them all encoded again. A width alone told the sources apart
        before: a vector of the same width under another task was read as this source's."""
        from engine.program.stock import vector_identity
        self._words_table()
        source = vector_identity()
        if self.connection.execute(f'SELECT "source" FROM main.{_q(INPUT_WORDS_SOURCE)}').fetchall() != [(source,)]:
            self.connection.execute(f'UPDATE main.{_q(INPUT_WORDS)} SET "vector" = NULL WHERE "vector" IS NOT NULL')
            self.connection.execute(f'DELETE FROM main.{_q(INPUT_WORDS_SOURCE)}')
            self.connection.execute(f'INSERT INTO main.{_q(INPUT_WORDS_SOURCE)} ("source") VALUES (?)', (source,))
            self.connection.commit()
        texts = [str(text) for text in texts]
        distinct = list(dict.fromkeys(texts))
        held = {}
        for start in range(0, len(distinct), 500):
            part = distinct[start:start + 500]
            held.update((text, np.frombuffer(blob, dtype=np.float32)) for text, blob in self.connection.execute(
                f'SELECT "text", "vector" FROM main.{_q(INPUT_WORDS)} WHERE "vector" IS NOT NULL AND "text" IN ({",".join("?" * len(part))})',
                part).fetchall())
        missing = [text for text in distinct if text not in held]
        if missing:
            with request_timing.span("input_words"):
                vectors = WORD_ENCODER(missing)
            self.connection.executemany(
                f'INSERT INTO main.{_q(INPUT_WORDS)} ("text", "vector") VALUES (?, ?) ON CONFLICT ("text") DO UPDATE SET "vector" = excluded."vector"',
                ((text, vector_blob(vector)) for text, vector in zip(missing, vectors)))
            self.connection.commit()
            held.update(zip(missing, np.asarray(vectors, dtype=np.float32)))
        if not texts:
            return np.zeros((0, 0), np.float32)
        return np.stack([held[text] for text in texts]).astype(np.float32)

    def connected(self, key, target, compute):
        """``compute()``, the workbook ``key`` connected by the request's links with its money columns read in
        ``target`` (``connected_workbook``), once per request: the compose probe and the delegate read it alike."""
        slot = (key, target)
        if slot not in self._connected:
            self._connected[slot] = compute()
        return self._connected[slot]

    def answered(self, key, question, compute):
        """``compute()``, the own-data path's answer to ``question`` over the workbook ``key``, once per request: the
        compose probe, the delegate and the world path's checks that ask one question share one set of Decisions
        calls. A served request's is kept by the process (``kept_reading``) under the workbook's identity, the question
        and the tab in view."""
        slot = (key, question)
        if slot not in self._answers:
            self._answers[slot] = (kept_reading((key, question, self.active_sheet), compute) if self.served
                                   else compute())
        return self._answers[slot]

    # ---- the knowledgebase part ----
    def catalog(self, table):
        """((column, PostgreSQL type), ...) of a knowledgebase table, in column order; () when it has none."""
        return self._base.catalog.get(table, ()) if self._base is not None else ()

    @staticmethod
    def _identity(table):
        """A request table's identity for this request: its name, columns and row objects. A question normalizes
        its tables more than once, each time into a new list of the same row lists."""
        rows = table["rows"]
        return (str(table["name"]), tuple(table["columns"]), len(rows),
                id(rows[0]) if rows else 0, id(rows[-1]) if rows else 0)

    def prepared_for(self, table):
        """The preparation this request already holds for ``table``, or None."""
        held = self._held.get(self._identity(table))
        rows = table["rows"]
        if held is None or (rows and (held[0][0] is not rows[0] or held[0][1] is not rows[-1])):
            return None
        return held[1]

    def add_preparation(self, preparation, table=None):
        """Hold the knowledgebase rows and labels ``preparation`` reaches, and remember it for ``table``."""
        if table is not None:
            rows = table["rows"]
            self._held[self._identity(table)] = ((rows[0], rows[-1]) if rows else (None, None), preparation)
        if self._base is None or preparation.key in self._prepared:
            return
        self._prepared[preparation.key] = preparation
        for table_name, block in preparation.reached.items():
            self.add_reached(table_name, block, commit=False)
        self._labels.update(preparation.labels)
        self.connection.commit()

    def add_reached(self, table_name, block, labels=None, commit=True):
        """Hold a knowledgebase table's rows ``block`` {"columns", "rows"} and their entities' ``labels``. Each
        entity's rows once, all of them: two tables naming one city hold its rows once, and a city with two rows
        keeps both, as PostgreSQL joined them."""
        if labels:
            self._labels.update(labels)
        if self._base is None or not self.catalog(table_name):
            return
        _create(self.connection, "knowledgebase", table_name, self.catalog(table_name))
        columns = list(block["columns"])
        key = columns.index("qid") if "qid" in columns else None
        held = self._reached.setdefault(table_name, set())
        fresh = [row for row in block["rows"] if key is None or row[key] not in held]
        held.update(row[key] for row in fresh if key is not None)
        known = {name for name, data_type in self.catalog(table_name) if data_type in _STORAGE}
        kept = [index for index, name in enumerate(columns) if name in known]
        self.connection.executemany(
            f"INSERT INTO knowledgebase.{_q(table_name)} ({', '.join(_q(columns[i]) for i in kept)}) "
            f"VALUES ({','.join('?' * len(kept))})",
            ([row[i] for i in kept] for row in fresh))
        if commit:
            self.connection.commit()

    def labels(self, qids):
        out = {qid: self._labels[qid] for qid in qids if qid in self._labels}
        missing = [qid for qid in qids if qid not in out]
        if missing and self._base is not None:
            for start in range(0, len(missing), 500):
                chunk = missing[start:start + 500]
                out.update(self.connection.execute(
                    f'SELECT qid, label FROM knowledgebase."_labels" WHERE qid IN ({",".join("?" * len(chunk))})',
                    chunk).fetchall())
        return out

    def load_rates(self, columns, days):
        """Hold the exchange rates of ``days`` (ISO days) with ``columns``: one row per currency and day."""
        if self._base is None:
            return
        held_days, held_columns = self._rates
        wanted = set(columns) | {"updated_at", "source", "source_release_id"}
        new_days = sorted(set(days) - held_days)
        new_columns = sorted(wanted - held_columns) if held_days else []
        all_columns = sorted(held_columns | wanted)
        if new_days:
            names, rows = knowledge().exchange_rates(all_columns, new_days)
            _insert(self.connection, "knowledgebase", "exchange_rate", list(names), rows)
        if new_columns:
            names, rows = knowledge().exchange_rates(new_columns, sorted(held_days))
            assignments = ", ".join(f"{_q(name)} = ?" for name in names[2:])
            if assignments:
                self.connection.executemany(
                    f'UPDATE knowledgebase."exchange_rate" SET {assignments} '
                    'WHERE "currency_code" = ? AND "date" = ?',
                    ([stored_value(value) for value in row[2:]] + [stored_value(row[0]), stored_value(row[1])] for row in rows))
        self._rates = (held_days | set(new_days), held_columns | wanted)
        self.connection.commit()

    def rate_codes(self):
        """The currencies the exchange rates held here (``load_rates``) convert from."""
        if not self.has_table("exchange_rate", "knowledgebase"):
            return ()
        return tuple(code for (code,) in self.connection.execute('SELECT DISTINCT "currency_code" FROM knowledgebase."exchange_rate" ORDER BY 1'))

    # ---- mappings ----
    def replace_mapping(self, source_table, source_column, target_table, target_column, kind, rows):
        """Hold ``rows`` as the mapping of ``source_table``'s ``source_column`` into ``target_table``'s ``target_column``
        (``kind``: MAPPING_KNOWLEDGEBASE, rows of MAPPING_COLUMNS[kind], or MAPPING_TABLE, rows of (value, target)), in
        place of the column's mapping of that kind before, and list it in the _mappings catalog. Returns the mapping's
        name (``mapping_name``). A column holds one mapping of each kind: a state column both mapped into the
        knowledgebase and a key into another tab's state column keeps both (the key's mapping dropped the
        knowledgebase's, and every served question on such a workbook failed on the missing table: fresh dev FD-0021,
        2026-12-01)."""
        self._mappings_table()
        old = self.mapping_of(source_table, source_column, kind)
        if old is not None:
            self.connection.execute(f"DROP TABLE IF EXISTS main.{_q(old)}")
            self.connection.execute(f'DELETE FROM main.{_q(MAPPINGS)} WHERE "name" = ?', (old,))
        name = base = mapping_name(source_table, source_column, target_table, target_column)
        taken = 1
        while self.has_table(name):
            taken += 1
            name = f"{base} {taken}"
        columns = MAPPING_COLUMNS[kind]
        self.connection.execute(f"CREATE TABLE main.{_q(name)} (" + ", ".join(f"{_q(c)} TEXT" for c in columns) + ")")
        self.connection.executemany(f"INSERT INTO main.{_q(name)} VALUES ({','.join('?' * len(columns))})", rows)
        self.connection.execute(f'INSERT INTO main.{_q(MAPPINGS)} VALUES (?, ?, ?, ?, ?, ?, ?)',
                                (name, source_table, source_column, target_table, target_column, kind,
                                 len({row[0] for row in rows})))
        self.connection.commit()
        return name

    def _mappings_table(self):
        self.connection.execute(
            f'CREATE TABLE IF NOT EXISTS main.{_q(MAPPINGS)} ("name" TEXT PRIMARY KEY, "source_table" TEXT, '
            '"source_column" TEXT, "target_table" TEXT, "target_column" TEXT, "kind" TEXT, "cells" INTEGER)')

    def mapping_of(self, source_table, source_column, kind):
        """The name of the mapping of ``kind`` that holds ``source_table``'s ``source_column``, or None."""
        if not self.has_table(MAPPINGS):
            return None
        row = self.connection.execute(f'SELECT "name" FROM main.{_q(MAPPINGS)} WHERE "source_table" = ? AND "source_column" = ? AND "kind" = ?',
                                      (source_table, source_column, kind)).fetchone()
        return row[0] if row else None

    def mappings(self, source_table=None, kind=None):
        """The _mappings catalog's rows (name, source_table, source_column, target_table, target_column, kind, cells), in
        the order they were written; those of ``source_table`` and of ``kind`` when given."""
        if not self.has_table(MAPPINGS):
            return []
        rows = self.connection.execute(f'SELECT * FROM main.{_q(MAPPINGS)} ORDER BY rowid').fetchall()
        return [row for row in rows if (source_table is None or row[1] == source_table) and (kind is None or row[5] == kind)]

    def has_table(self, name, schema="main"):
        return self.connection.execute(
            f"SELECT 1 FROM {_q(schema)}.sqlite_master WHERE type IN ('table', 'view') AND name = ?",
            (name,)).fetchone() is not None

    def select_in(self, sql_head, values, chunk=500):
        """Rows of ``sql_head`` (a SELECT ending in ``IN``) over ``values``, read in chunks."""
        values = list(values)
        rows = []
        for start in range(0, len(values), chunk):
            part = values[start:start + chunk]
            rows.extend(self.connection.execute(f"{sql_head} ({','.join('?' * len(part))})", part).fetchall())
        return rows

    def close(self):
        self.connection.close()


def _cell(value, affinity):
    if value is None:
        return None
    if affinity in ("INTEGER", "REAL"):
        return sqlite_numeric(value, affinity)
    return str(value)


@contextmanager
def request_database(active_sheet=None):
    """Serve one request on its own database: the knowledgebase's base image attached, the request's tables loaded
    as it reads them; ``active_sheet``, the tab the client has in view (``RequestDatabase.active_sheet``). Nested calls
    share the outer request's database."""
    if _DATABASE.get() is not None:
        yield _DATABASE.get()
        return
    with request_timing.span("prepare_database"):
        database = RequestDatabase(knowledge().base(), active_sheet)
    token = _DATABASE.set(database)
    try:
        yield database
    finally:
        _DATABASE.reset(token)
        database.close()


def current_database():
    """The request's database, or None outside a served request."""
    return _DATABASE.get()


def encode_words(texts):
    """The unit vectors of ``texts`` (float32 rows): the stock reader's, the deployment's source (engine/program/stock.py)."""
    from engine.program.stock import stock_reader
    return stock_reader().encode(list(texts))


# What encodes the request's words (input_vectors): the stock reader's source. The key head's trainer reads its store of
# bge-m3 vectors through it (training/keys/features.py), and a hermetic test its recorded vectors (tests/recorded.py).
WORD_ENCODER = encode_words


def input_vectors(texts):
    """The unit vectors of ``texts``, cells and names of the request's tables, as engine/relations.py reads keys:
    held in the request database's input_words (RequestDatabase.word_vectors), WORD_ENCODER's outside one."""
    database = _DATABASE.get()
    if database is not None:
        return database.word_vectors(texts)
    return WORD_ENCODER(list(texts))


@contextmanager
def scratch_database():
    """A database for one call outside a served request (an evaluator, a hermetic test): the caller's tables
    and no knowledgebase."""
    current = _DATABASE.get()
    if current is not None:
        yield current
        return
    database = RequestDatabase(None)
    token = _DATABASE.set(database)
    try:
        yield database
    finally:
        _DATABASE.reset(token)
        database.close()


# ---------------------------------------------------------------------------------------------------------------
# The own-data path's workbook
# ---------------------------------------------------------------------------------------------------------------

# The own-data readings this process made for served requests: (workbook identity, question, tab in view) -> the
# path's answer. A workbook's identity is its content's and its links' (prepared_workbook, connected_workbook), so a
# kept reading is the one the same question would get again: a second request for it on this instance reads the
# first's, or waits for it while it runs, and makes no Decisions call.
READINGS_KEPT = 256
_READINGS: OrderedDict = OrderedDict()
_READINGS_LOCK = threading.Lock()
_READING: dict = {}                             # slot -> set when its reading in progress ends


def kept_reading(slot, compute):
    """``compute()`` for ``slot``, once per process: kept, or computed while another request's computation of it is
    waited for. A reading made while a Decisions call went unanswered (engine/llm.py ``unanswered``) is not kept."""
    from engine.llm import unanswered
    from engine.request_deadline import remaining
    while True:
        with _READINGS_LOCK:
            if slot in _READINGS:
                _READINGS.move_to_end(slot)
                request_timing.count("reading_kept")
                return _READINGS[slot]
            running = _READING.get(slot)
            owner = running is None
            if owner:
                running = _READING[slot] = threading.Event()
        if not owner:
            left = remaining()                  # raises once the request's budget is spent
            with request_timing.span("reading_wait"):
                running.wait(timeout=min(120.0, left) if left is not None else 120.0)
            continue
        try:
            before = unanswered()
            value = compute()
            if unanswered() == before:
                with _READINGS_LOCK:
                    _READINGS[slot] = value
                    while len(_READINGS) > READINGS_KEPT:
                        _READINGS.popitem(last=False)
            return value
        finally:
            with _READINGS_LOCK:
                _READING.pop(slot, None)
            running.set()


# identity -> (its preparation, its cells, its workbook's identity), oldest use first: a workbook's own preparation
# under the workbook's identity, each connected form of it under the form's (connected_workbook)
_WORKBOOKS: OrderedDict = OrderedDict()
_WORKBOOKS_LOCK = threading.Lock()
_PREPARING: dict[str, "_Preparing"] = {}     # workbook identity -> its preparation in progress
_GRID_KEYS: OrderedDict = OrderedDict()     # ids of a workbook's grids -> (weak references to them, identity, cells)
_GRID_KEYS_LOCK = threading.Lock()
GRID_KEYS_KEPT = 64


KEY_ROWS = 512      # rows of a grid written into the workbook's key a piece at a time
_KEY_JSON = functools.partial(json.dumps, default=str, ensure_ascii=False, separators=(",", ":"))


def _workbook_json(tabs):
    """The text of ``json.dumps(tabs, default=str, ensure_ascii=False, separators=(",", ":"))``, the workbook's key's
    content, in pieces: each list a tab holds (its rows) written KEY_ROWS items at a time, never the whole workbook as
    one text. The pieces joined are that text exactly, so a key is the one it was. The whole text and its UTF-8 bytes
    raised the process's private memory 0.20 GiB at the key of DataBench test's 068_WorldBank_Awards (4.8 million
    cells; 2026-12-21), and no more than the pieces' at once now."""
    yield "["
    for at, tab in enumerate(tabs):
        if at:
            yield ","
        if not isinstance(tab, dict) or not all(isinstance(name, str) for name in tab):
            yield _KEY_JSON(tab)
            continue
        yield "{"
        for place, (name, value) in enumerate(tab.items()):
            yield ("," if place else "") + _KEY_JSON(name) + ":"
            if not isinstance(value, list) or not value:
                yield _KEY_JSON(value)
                continue
            yield "["
            for start in range(0, len(value), KEY_ROWS):
                yield ("," if start else "") + _KEY_JSON(value[start:start + KEY_ROWS])[1:-1]
            yield "]"
        yield "}"
    yield "]"


def workbook_key(tabs):
    """(identity, cells) of the workbook whose tabs are ``tabs``: the hash of the tabs, computed once while the same
    grids live. A sheet the server's parse cache keeps (engine/server.py) is the same grids for every question on it,
    and a question reads its workbook in the compose probe, the delegate and a decomposition's leaves. The memo refers
    to the grids weakly (engine/tables.py Grid) and holds none: it held each grid, so that its id could not be reused,
    and a workbook the server parses anew for every question (past the parse cache) stayed in memory once a question,
    up to 64 (DataBench test's 068_WorldBank_Awards, 4.8 million cells, 2026-12-21). A grid that is no Grid is hashed
    every time."""
    from engine.tables import Grid
    ids = tuple(id(tab) for tab in tabs)
    with _GRID_KEYS_LOCK:
        held = _GRID_KEYS.get(ids)
        if held is not None and all(ref() is tab for ref, tab in zip(held[0], tabs)):
            _GRID_KEYS.move_to_end(ids)
            return held[1], held[2]
    digest = hashlib.sha256()
    for piece in _workbook_json(tabs):
        digest.update(piece.encode("utf-8"))
    key = digest.hexdigest()
    cells = sum(len(row) for tab in tabs for row in tab.get("rows") or ())
    if all(isinstance(tab, Grid) for tab in tabs):
        with _GRID_KEYS_LOCK:
            _GRID_KEYS[ids] = (tuple(weakref.ref(tab) for tab in tabs), key, cells)
            while len(_GRID_KEYS) > GRID_KEYS_KEPT:
                _GRID_KEYS.popitem(last=False)
    return key, cells


def prepared_workbook(tables, conversation=None):
    """(identity, preparation) of the workbook the own-data path reads for a request's tables: one tab per table, in
    the tables' order, each the table's grid (engine/tables.py table_grid). Prepared once per content
    (engine/program/answer.py prepare) and kept with its connected forms, the least recently read workbook first out,
    while ``WORKBOOK_CACHE_CELLS`` hold (``_let_go``); a workbook past LARGE_WORKBOOK_CELLS is prepared while no other
    such one is (``_one_large``).
    Concurrent requests for identical content share one preparation. Waiters use the result even
    when it exceeds the cache budget. They retry if the preparation failed. RequestDatabase keeps
    the result for later calls in the same request. Raises LLMUnavailable if a Decisions call fails.

    In a conversation (``conversation``, else a served request's: engine/deterministic/context.py) a workbook of
    WORKBOOK_STORED_CELLS cells or more is also kept in chat.prepared_table (``WORKBOOK_FORMAT``): another instance reads
    it there, or waits for the one computing it (``claim``) and reads it then, instead of preparing it again."""
    tabs = [table["grid"] for table in tables]
    key, cells = workbook_key(tabs)
    database = current_database()
    if database is not None and database._workbook is not None and database._workbook[0] == key:
        return key, database._workbook[1]
    prepared = _shared_workbook(key, cells, tabs, conversation)
    if database is not None:
        database._workbook = (key, prepared)
    return key, prepared


class _Preparing:
    """A workbook's preparation in progress: ``done`` is set when it ends, ``prepared`` its result when it succeeded."""
    __slots__ = ("done", "prepared")

    def __init__(self):
        self.done = threading.Event()
        self.prepared = None


def _shared_workbook(key, cells, tabs, conversation):
    """prepared_workbook's preparation of the workbook ``key``: kept, read from its waiters' preparation in progress, read
    from chat.prepared_table, or prepared here."""
    from engine.program.answer import prepare
    from engine.sheet import workbook_from_json
    if cells < WORKBOOK_STORED_CELLS:
        conversation = None
    elif conversation is None:
        from engine.deterministic.context import current_analysis_context
        context = current_analysis_context()
        conversation = context.conversation_id if context is not None else None
    while True:
        with _WORKBOOKS_LOCK:
            held = _WORKBOOKS.get(key)
            if held is not None:
                _WORKBOOKS.move_to_end(key)
                return held[0]
            in_progress = _PREPARING.get(key)
            if in_progress is None:
                mine = _PREPARING[key] = _Preparing()
                break
        with request_timing.span("prepare_workbook_wait"):     # one preparation per workbook at a time: read its result
            in_progress.done.wait()
        if in_progress.prepared is not None:
            return in_progress.prepared
    try:
        record, version = workbook_record_key(key), workbook_version()
        prepared = _stored_workbook(conversation, record, version)
        if prepared is None:
            with claim(conversation, record, version) as held:
                if held.waited:
                    prepared = _stored_workbook(conversation, record, version)
                if prepared is None:
                    from engine.llm import unanswered
                    before = unanswered()
                    if _prepared_before(key):         # this content prepared again in this process: the cache let it go
                        request_timing.count("prepare_workbook_again")
                    with _one_large(cells) as large:
                        if large:
                            _make_room(cells)
                        with request_timing.span("prepare_workbook"):
                            prepared = prepare(workbook_from_json({"name": "", "tabs": tabs}))
                    if conversation and unanswered() == before:
                        ready = prepared
                        held.then(lambda: _store_workbook(conversation, record, version, ready, cells))
        _keep_workbook(key, prepared, cells)
        mine.prepared = prepared
    finally:
        with _WORKBOOKS_LOCK:
            _PREPARING.pop(key)
        mine.done.set()
    return prepared


_PREPARED_KEYS: OrderedDict = OrderedDict()   # the identities of the workbooks this process prepared, the latest last
PREPARED_KEYS_HELD = 4096


def _prepared_before(key: str) -> bool:
    """Whether this process prepared the workbook ``key`` before (its result since let go, or failed), noting it now."""
    with _WORKBOOKS_LOCK:
        seen = key in _PREPARED_KEYS
        _PREPARED_KEYS[key] = None
        _PREPARED_KEYS.move_to_end(key)
        while len(_PREPARED_KEYS) > PREPARED_KEYS_HELD:
            _PREPARED_KEYS.popitem(last=False)
    return seen


def workbook_record_key(identity) -> str:
    """The key in chat.prepared_table of the prepared workbook whose identity (``workbook_key``) is ``identity``."""
    return hashlib.sha256(("prepared-workbook|" + identity).encode("utf-8")).hexdigest()


@functools.cache
def workbook_version() -> str:
    """The version a prepared workbook is kept at: the record's format, the runtime bundle's manifest and every engine
    source file. A stored workbook is the code's own objects, so only the code that wrote it reads it: a release prepares
    its conversations' workbooks afresh, as it did before they were stored."""
    from engine.config import DATA_DIR
    digest = hashlib.sha256()
    try:
        digest.update((Path(DATA_DIR) / "weights_manifest.json").read_bytes())
    except OSError:
        pass
    root = Path(__file__).resolve().parent
    for path in sorted(root.rglob("*.py")):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(path.read_bytes())
    return f"workbook|{WORKBOOK_FORMAT}|{digest.hexdigest()[:24]}"


# What a stored workbook may name beside the classes of the modules below: the containers and values a compiled
# workbook holds. A record naming anything else (a function, another module) is refused and prepared again.
_WORKBOOK_MODULES = ("engine.sheet.", "engine.program.", "engine.named.")
_WORKBOOK_GLOBALS = frozenset({
    ("builtins", "set"), ("builtins", "frozenset"), ("builtins", "list"), ("builtins", "dict"), ("builtins", "tuple"),
    ("builtins", "int"), ("builtins", "float"), ("builtins", "str"), ("builtins", "bool"),
    ("collections", "OrderedDict"), ("collections", "defaultdict"), ("collections", "Counter"),
    ("decimal", "Decimal"), ("datetime", "date"), ("datetime", "datetime"), ("datetime", "time"),
    ("datetime", "timedelta"),
})


class _WorkbookUnpickler(pickle.Unpickler):
    """Reads a stored workbook back into the classes of the sheet compiler and the Decisions path alone."""

    def find_class(self, module, name):
        if (module, name) in _WORKBOOK_GLOBALS or (module.startswith(_WORKBOOK_MODULES) and "." not in name):
            found = super().find_class(module, name)
            if isinstance(found, type):
                return found
        raise pickle.UnpicklingError(f"a stored workbook names {module}.{name}")


class _RecordTooLarge(Exception):
    """A stored form past WORKBOOK_RECORD_MOST: the pickling stops there."""


class _Compressing:
    """A file the pickler writes into, compressed as it comes, never holding the uncompressed form whole (a workbook of
    millions of cells pickles to hundreds of MB): stops at WORKBOOK_RECORD_MOST compressed bytes."""

    def __init__(self):
        self.compressor, self.parts, self.size = zlib.compressobj(1), [], 0

    def write(self, data):
        part = self.compressor.compress(data)
        if part:
            self.parts.append(part)
            self.size += len(part)
            if self.size > WORKBOOK_RECORD_MOST:
                raise _RecordTooLarge
        return len(data)

    def blob(self):
        self.parts.append(self.compressor.flush())
        return b"".join(self.parts)


class _Decompressing:
    """A file the unpickler reads, decompressed as it is read (the pickle's frames, 64 KB each)."""

    def __init__(self, blob):
        self.decompressor, self.blob, self.at, self.held = zlib.decompressobj(), blob, 0, bytearray()

    def _more(self):
        return bool(self.decompressor.unconsumed_tail) or self.at < len(self.blob)

    def _fill(self, size):
        while len(self.held) < size:
            if self.decompressor.unconsumed_tail:
                source = self.decompressor.unconsumed_tail
            elif self.at < len(self.blob):
                source = self.blob[self.at:self.at + (1 << 20)]
                self.at += len(source)
            else:
                self.held += self.decompressor.flush()
                return
            self.held += self.decompressor.decompress(source, max(size - len(self.held), 1 << 16))

    def read(self, size=-1):
        self._fill(size if size >= 0 else 1 << 62)
        taken = bytes(self.held[:size]) if size >= 0 else bytes(self.held)
        del self.held[:len(taken)]
        return taken

    def readline(self):
        while b"\n" not in self.held and self._more():
            self._fill(len(self.held) + (1 << 16))
        end = self.held.find(b"\n")
        return self.read(end + 1 if end >= 0 else len(self.held))


def workbook_blob(prepared) -> bytes | None:
    """The stored form of a prepared workbook, or None when it is past WORKBOOK_RECORD_MOST or names what the reader
    refuses (it is then prepared wherever it is asked for)."""
    stream = _Compressing()
    try:
        pickle.dump(prepared, stream, protocol=5)
    except _RecordTooLarge:
        return None
    blob = stream.blob()
    try:
        workbook_from_blob(blob)
    except pickle.UnpicklingError as error:
        print(f"[prepared] workbook not stored: {error}", flush=True)
        return None
    return blob


def workbook_from_blob(blob):
    """A prepared workbook from its stored form (workbook_blob's inverse)."""
    return _WorkbookUnpickler(_Decompressing(blob)).load()  # nosec B301 - the engine's own classes alone


def _stored_workbook(conversation, record, version):
    """The prepared workbook ``conversation`` (or another conversation of its owner) keeps under ``record``, or None."""
    if not conversation:
        return None
    with request_timing.span("prepare_workbook_read"):
        blob = read_stored_records(conversation, [record], version).get(record)
        if blob is None:
            return None
        try:
            prepared = workbook_from_blob(blob)
        except (pickle.UnpicklingError, zlib.error, EOFError, AttributeError, TypeError, ValueError) as error:
            print(f"[prepared] stored workbook unread: {type(error).__name__}", flush=True)
            return None
    request_timing.count("workbook_stored")
    return prepared


def _store_workbook(conversation, record, version, prepared, cells):
    """Keep ``prepared``, a workbook of ``cells``, for ``conversation`` (store_record), when its stored form is kept
    (workbook_blob): the form is written and read back, a second copy of the workbook while it lasts, so a large
    workbook's is written while no other large workbook is prepared or written (_one_large)."""
    with _one_large(cells):
        blob = workbook_blob(prepared)
    if blob is not None:
        store_record(conversation, record, version, blob)


_LARGE_WORKBOOK = threading.Lock()     # held while a workbook past LARGE_WORKBOOK_CELLS is prepared or its record written


@contextmanager
def _one_large(cells):
    """The block runs alone among the preparations and record writings of workbooks past LARGE_WORKBOOK_CELLS, and is
    given whether ``cells`` is one: a workbook within them waits for nothing, so no small request queues behind a large
    one. A request waiting its turn gives up when its budget is spent (RequestTimedOut)."""
    if cells <= LARGE_WORKBOOK_CELLS:
        yield False
        return
    from engine.request_deadline import remaining
    with request_timing.span("prepare_large_wait"):
        while not _LARGE_WORKBOOK.acquire(timeout=1.0):
            remaining()                                   # raises once the request's budget is spent
    try:
        yield True
    finally:
        _LARGE_WORKBOOK.release()


def _make_room(cells):
    """Let go of the kept workbooks that a workbook of ``cells`` pushes out of the cache once it is kept
    (_keep_workbook), before it is prepared rather than after: what they hold is free while it is prepared."""
    if cells <= WORKBOOK_CACHE_CELLS:
        with _WORKBOOKS_LOCK:
            _let_go(None, cells)


def _keep_workbook(key, prepared, cells, of=None):
    """Keep ``prepared``, of ``cells``, under ``key``: a workbook's own preparation, or a connected form of the workbook
    ``of`` (connected_workbook), which is kept only while its workbook is. Neither is kept when it alone is past the
    cache's cells."""
    if cells > WORKBOOK_CACHE_CELLS:
        return
    with _WORKBOOKS_LOCK:
        if of is not None and of not in _WORKBOOKS:
            return
        _WORKBOOKS[key] = (prepared, cells, of or key)
        _WORKBOOKS.move_to_end(key)
        _let_go(of or key)


def _let_go(used, room=0):
    """With the cache's lock held: while the kept cells and ``room`` are past the cache's, the least recently read
    workbook goes, with its connected forms (a workbook is as recently read as its latest read part). Never the workbook
    ``used``, the one a request is reading: of its forms, those past REQUEST_FORMS go, least recently read first, while
    it alone is past the cache.

    A connected form holds its workbook's tables (engine/program/connected.py connect), so a form kept without its
    workbook frees almost nothing, and the workbook is read to find its form. Let go one part at a time, DataBench
    test's 079_Coffee with a column of US states (2,385,872 cells, its connected form 2,982,320, a cache of 5,000,000)
    kept its form alone, and each of four questions read its stored record or prepared it again and connected it again:
    170 s, 193 s, 154 s and 169 s through the served entry on the workstation (2026-12-22), where a workbook kept with
    its form is read at once."""
    held = sum(entry[1] for entry in _WORKBOOKS.values()) + room
    if held <= WORKBOOK_CACHE_CELLS:
        return
    parts: dict = {}                              # workbook -> its kept parts, the most recently read first
    for identity in reversed(_WORKBOOKS):
        parts.setdefault(_WORKBOOKS[identity][2], []).append(identity)
    for workbook in reversed(list(parts)):        # the least recently read workbook first
        if held <= WORKBOOK_CACHE_CELLS:
            return
        if workbook != used:
            for identity in parts[workbook]:
                held -= _WORKBOOKS.pop(identity)[1]
    forms = [identity for identity in reversed(parts.get(used, ())) if identity != used]
    while held > WORKBOOK_CACHE_CELLS and len(forms) > REQUEST_FORMS:
        held -= _WORKBOOKS.pop(forms.pop(0))[1]


def connected_workbook(key, prepared, links, connection, target=None, said=None, days=None):
    """(identity, preparation) of the workbook ``key`` with what the request's ``links`` connect
    (engine/program/connected.py), its amounts read in ``target`` when one is given, by what the sheet says each is in
    (``said``) and the days they are of (``days``: engine/program/answer.py Currencies): the reached columns are
    read on the request's ``connection``, and the preparation is kept by the workbook and what they hold, so requests
    reaching the same knowledgebase rows share it, and kept with its workbook (_keep_workbook). The workbook's own
    (key, preparation) when nothing links."""
    from engine.program.answer import prepare_catalog
    from engine.program.connected import connect, linked_columns, links_on, reach
    placed = links_on(prepared.catalog, links, target, said, days)
    if not placed:
        return key, prepared
    reached = reach(prepared.catalog, placed, connection)
    identity = hashlib.sha256(json.dumps([key, [repr(link) for link in placed], reached], default=str, ensure_ascii=False,
                                         separators=(",", ":")).encode("utf-8")).hexdigest()
    with _WORKBOOKS_LOCK:
        held = _WORKBOOKS.get(identity)
        if held is not None:
            _WORKBOOKS.move_to_end(identity)
            return identity, held[0]
    with request_timing.span("prepare_connected"):
        catalog = connect(prepared.catalog, placed, reached)
        connected = prepare_catalog(catalog, prepared.typed, linked_columns(placed), prepared.scales, prepared.groups, prepared.arranged, prepared.nones, prepared.leftovers, prepared.named, prepared.units, prepared.tallies)
    _keep_workbook(identity, connected, sum(len(table.lines) * len(table.columns) for table in catalog.tables), of=key)
    return identity, connected


def worked_workbook(key, prepared, totals, of, gathered=None):
    """(identity, preparation) of the workbook ``key`` (a connected form of ``of``, or itself) with what one tab's rows come
    to for each row of another, or for each line of the table a question needs ``gathered`` from several tabs (``totals``:
    engine/program/closed.py Rolled, Gathered; engine/program/rolled.py). Kept with its workbook as its connected forms are
    (_keep_workbook). The workbook's own (key, preparation) where it gains no column."""
    from engine.program.answer import prepare_catalog
    from engine.program.rolled import rolled
    identity = hashlib.sha256(json.dumps([key, [repr(one) for one in totals], repr(gathered)]).encode("utf-8")).hexdigest()
    with _WORKBOOKS_LOCK:
        held = _WORKBOOKS.get(identity)
        if held is not None:
            _WORKBOOKS.move_to_end(identity)
            return identity, held[0]
    with request_timing.span("prepare_worked"):
        catalog = rolled(prepared.catalog, totals, gathered)
        if catalog is prepared.catalog:
            return key, prepared
        form = prepare_catalog(catalog, prepared.typed, prepared.linked, prepared.scales, prepared.groups, prepared.arranged, prepared.nones, prepared.leftovers, prepared.named, prepared.units, prepared.tallies)
    _keep_workbook(identity, form, sum(len(table.lines) * len(table.columns) for table in catalog.tables), of=of)
    return identity, form


# ---------------------------------------------------------------------------------------------------------------
# Table preparations
# ---------------------------------------------------------------------------------------------------------------

def table_key(table):
    """The identity of a table's content as preparation reads it: its name, columns and rows, without the columns
    a dataset op synthesizes (a currency claim's constant code, which no route reads)."""
    from engine.dataset_semantics import is_synthetic_currency_column
    kept = [index for index, column in enumerate(table["columns"]) if not is_synthetic_currency_column(column)]
    payload = [str(table["name"]), [str(table["columns"][i]) for i in kept],
               [[row[i] if i < len(row) else None for i in kept] for row in table["rows"]]]
    return hashlib.sha256(json.dumps(payload, default=str, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


class TablePreparation:
    """What one table needs from the knowledgebase (see the module docstring)."""

    def __init__(self, key, version, record):
        self.key = key
        self.version = version
        self.routes = {(table, column): world for table, column, world in record.get("routes", ())}
        self.typing = record.get("typing", [])
        # column -> {"type": world type, "cells": {cell: match}} for each routed column (engine/entities.py)
        self.columns = record.get("columns", {})
        # column -> {"label", "qid", "matches": {cell: qid or None}} for a column of non-geographic entities
        self.nongeo = record.get("nongeo", {})
        # knowledgebase table -> {"columns": [...], "rows": [[...]]}: the rows the matches reach
        self.reached = record.get("reached", {})
        self.labels = record.get("labels", {})
        # What a question read later and kept with the preparation in this process: the nearest names of a
        # non-geographic column's cells that matched no name exactly (KnowledgeQuery._nongeo_matches).
        self.extras = {}
        self.record = record

    def encode(self):
        return zlib.compress(json.dumps(self.record, ensure_ascii=False, separators=(",", ":"),
                                        default=str).encode("utf-8"), 6)

    @classmethod
    def decode(cls, key, version, blob):
        return cls(key, version, json.loads(zlib.decompress(blob).decode("utf-8")))

    def size(self):
        if getattr(self, "_size", None) is None:
            self._size = len(json.dumps(self.record, default=str))
        return self._size


class Preparations:
    """Table preparations, from this process's cache, chat.prepared_table, or computed (see the module docstring)."""

    def __init__(self):
        self._cache = OrderedDict()            # (key, version) -> TablePreparation
        self._bytes = 0
        self._lock = threading.Lock()
        self._running = {}                     # (key, version) -> Event of the computation in progress

    def get(self, resolver, table, conversation=None):
        """The preparation of ``table``: cached, stored for ``conversation``, else computed by ``resolver`` (the
        world planner, whose models and PostgreSQL reads type and match the cells) and stored. One computed while a
        Decisions call went unanswered (engine/llm.py ``unanswered``: cells the API was not asked about count as
        matching no word, and a column can miss its table) is this request's alone: neither cached nor stored."""
        from engine.llm import unanswered
        key = table_key(table)
        _world, version = knowledge().versions()
        version = f"{PREPARATION_FORMAT}|{version}"
        slot = (key, version)
        while True:
            with self._lock:
                hit = self._cache.get(slot)
                if hit is not None:
                    self._cache.move_to_end(slot)
                    request_timing.count("prepared_cached")
                    return hit
                running = self._running.get(slot)
                if running is None:
                    running = self._running[slot] = threading.Event()
                    owner = True
                else:
                    owner = False
            if not owner:
                from engine.request_deadline import remaining
                left = remaining()                      # raises once the request's budget is spent
                with request_timing.span("prepare_wait"):
                    running.wait(timeout=min(600.0, left) if left is not None else 600.0)
                continue
            try:
                preparation = self._read_stored(conversation, key, version)
                if preparation is not None:
                    request_timing.count("prepared_stored")
                    self._keep(slot, preparation)
                    return preparation
                with claim(conversation, key, version) as held:
                    if held.waited:
                        preparation = self._read_stored(conversation, key, version)
                    if preparation is not None:
                        request_timing.count("prepared_elsewhere")
                    else:
                        before = unanswered()
                        with request_timing.span("prepare_table"):
                            preparation = TablePreparation(key, version, resolver.prepare_table(table))
                        request_timing.count("prepared_computed")
                        if unanswered() != before:
                            request_timing.count("prepared_unanswered")
                            return preparation
                        if conversation:
                            self._store(conversation, preparation)
                self._keep(slot, preparation)
                return preparation
            finally:
                with self._lock:
                    self._running.pop(slot, None)
                running.set()

    def _keep(self, slot, preparation):
        with self._lock:
            self._cache[slot] = preparation
            self._bytes += preparation.size()
            self._evict()

    def keep_extra(self, preparation, key, value, size):
        """Keep ``value`` with ``preparation`` (TablePreparation.extras), counted against the cache's bytes."""
        with self._lock:
            preparation.extras[key] = value
            preparation._size = preparation.size() + size
            if any(cached is preparation for cached in self._cache.values()):
                self._bytes += size
                self._evict()
        return value

    def _evict(self):
        while self._bytes > PREPARATION_CACHE_BYTES and len(self._cache) > 1:
            _slot, old = self._cache.popitem(last=False)
            self._bytes -= old.size()

    @staticmethod
    def _read_stored(conversation, key, version):
        if not conversation:
            return None
        blob = read_stored_records(conversation, [key], version).get(key)
        return TablePreparation.decode(key, version, blob) if blob is not None else None

    @staticmethod
    def _store(conversation, preparation):
        """Keep ``preparation`` for ``conversation`` (store_record)."""
        store_record(conversation, preparation.key, preparation.version, preparation.encode())


_PREPARATIONS = Preparations()


def preparations():
    return _PREPARATIONS


def read_stored_records(conversation, keys, version) -> dict[str, bytes]:
    """The records kept in chat.prepared_table under ``keys`` at ``version``, by key: ``conversation``'s own, else the
    newest another conversation of its owner keeps. A key is the content's (``table_key``, ``vectors_key``), so the same
    sheets opened in a new chat are prepared already; they were prepared again for every chat, the 2 MB file's 70 to
    147 s each time (2026-12-11)."""
    if not conversation or not keys:
        return {}
    from engine.pg import _pg
    connection = _pg()
    try:
        cursor = connection.cursor()
        cursor.execute('SELECT DISTINCT ON (kept.table_key) kept.table_key, kept.record FROM "chat"."prepared_table" kept '
                       'WHERE kept.table_key = ANY(%s) AND kept.preparation_version = %s AND (kept.conversation_id = %s '
                       'OR kept.conversation_id IN (SELECT theirs.conversation_id FROM "chat"."user_conversation" mine '
                       'JOIN "chat"."user_conversation" theirs ON theirs.user_id = mine.user_id '
                       'WHERE mine.conversation_id = %s)) '
                       'ORDER BY kept.table_key, (kept.conversation_id = %s) DESC, kept.prepared_at DESC',
                       (list(keys), version, conversation, conversation, conversation))
        rows = cursor.fetchall()
        connection.commit()
    finally:
        connection.close()
    return {key: bytes(record) for key, record in rows}


def read_records_at(conversation, version) -> dict[str, bytes]:
    """Every record ``conversation`` keeps in chat.prepared_table at ``version``, by key."""
    if not conversation:
        return {}
    from engine.pg import _pg
    connection = _pg()
    try:
        cursor = connection.cursor()
        cursor.execute('SELECT table_key, record FROM "chat"."prepared_table" '
                       'WHERE conversation_id = %s AND preparation_version = %s', (conversation, version))
        rows = cursor.fetchall()
        connection.commit()
    finally:
        connection.close()
    return {key: bytes(record) for key, record in rows}


def store_record(conversation, key, version, blob) -> None:
    """Keep ``blob`` for ``conversation`` in chat.prepared_table under ``key``: its newest STORED_PER_CONVERSATION
    records stay. A record is derived data, rebuilt when missing, so it is not counted against the user's storage."""
    from engine.pg import _pg
    connection = _pg()
    try:
        cursor = connection.cursor()
        cursor.execute(
            'INSERT INTO "chat"."prepared_table" (conversation_id, table_key, preparation_version, record, '
            'record_bytes) SELECT %s, %s, %s, %s, %s WHERE EXISTS '
            '(SELECT 1 FROM "chat"."conversation" WHERE conversation_id = %s) '
            'ON CONFLICT (conversation_id, table_key) DO UPDATE SET preparation_version = '
            'EXCLUDED.preparation_version, record = EXCLUDED.record, record_bytes = EXCLUDED.record_bytes, '
            'prepared_at = now()',
            (conversation, key, version, blob, len(blob), conversation))
        cursor.execute(
            'DELETE FROM "chat"."prepared_table" WHERE conversation_id = %s AND table_key IN '
            '(SELECT table_key FROM "chat"."prepared_table" WHERE conversation_id = %s '
            'ORDER BY prepared_at DESC, table_key OFFSET %s)',
            (conversation, conversation, STORED_PER_CONVERSATION))
        connection.commit()
    except Exception as error:                       # noqa: BLE001 - a record is rebuilt when missing
        connection.rollback()
        print(f"[prepared] store skipped: {type(error).__name__}", flush=True)
    finally:
        connection.close()


_CLAIMED = set()                  # (conversation, key, version) this process holds the claim of (``claim``)
_CLAIMED_LOCK = threading.Lock()


class Claim:
    """A claim in its block (``claim``): ``waited``, whether another held it and this process waited for it; ``then``,
    work run in a thread of its own once the block ends, the claim held until it is done: storing a record there keeps
    the computing request from waiting for it, while a waiter still reads the record stored."""
    __slots__ = ("waited", "work")

    def __init__(self, waited=False):
        self.waited = waited
        self.work = None

    def then(self, work):
        self.work = work


def _after_claim(work, connection, slot):
    """Run a claim's ``then`` work in a thread of its own, then release the claim (``slot`` unmarked, ``connection``
    given back: the pool's DISCARD ALL releases its lock)."""
    def run():
        try:
            work()
        except Exception as error:                   # noqa: BLE001 - a record is rebuilt when missing
            print(f"[prepared] after a claim: {type(error).__name__}", flush=True)
        finally:
            if slot is not None:
                with _CLAIMED_LOCK:
                    _CLAIMED.discard(slot)
            if connection is not None:
                connection.close()
    threading.Thread(target=run, name="claim-after", daemon=True).start()


@contextmanager
def claim(conversation, key, version):
    """Claim, across the instances, the computing of ``conversation``'s record ``key`` at ``version``: a session advisory
    lock (CLAIM_CLASS) held by a connection of this process until the block ends, released with it (the pool's DISCARD
    ALL, engine/pg.py) or when the process dies. Yields a ``Claim``: its ``waited`` False when this process holds the
    claim at once; True when another held it and this one waited for it, at most CLAIM_WAIT_MOST seconds or what is left
    of the request's budget: the record is then stored, unless the other failed or the wait ended first, so the caller
    reads it again before computing it. Work given to its ``then`` runs after the block, the claim held until it ends.
    Without a conversation nothing is claimed (nothing is stored).

    A synced sheet is prepared by the instance that took the sync and its first question by the instance that took the
    question, each computing the same records: the 12,165-row childcare file's tables were prepared in 70.5 s on one
    instance and in 83.5 s on another at once (release gate of 29b597f5, 2026-12-12). With the claim a question waits for
    the sync's record, and its own instance prepares what the sync has not begun (the sync begins its vectors and its
    tables at once, prepare_sheets)."""
    state = Claim()
    if not conversation:
        try:
            yield state
        finally:
            if state.work is not None:
                _after_claim(state.work, None, None)
        return
    import psycopg2
    from engine.pg import _pg
    from engine.request_deadline import remaining
    name = f"{conversation}|{key}|{version}"
    connection = _pg()
    handed = False
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT pg_try_advisory_lock(%s, hashtext(%s))", (CLAIM_CLASS, name))
        held = bool(cursor.fetchone()[0])
        connection.commit()
        waited = not held
        if waited:
            left = remaining()                      # raises once the request's budget is spent
            wait = CLAIM_WAIT_MOST if left is None else min(CLAIM_WAIT_MOST, left)
            milliseconds = str(max(1, int(wait * 1000)))
            try:
                with request_timing.span("prepare_claim_wait"):
                    cursor.execute("SELECT set_config('lock_timeout', %s, false), set_config('statement_timeout', %s, false)",
                                   (milliseconds, milliseconds))
                    cursor.execute("SELECT pg_advisory_lock(%s, hashtext(%s))", (CLAIM_CLASS, name))
                connection.commit()
                held = True
            except (psycopg2.errors.LockNotAvailable, psycopg2.errors.QueryCanceled):
                connection.rollback()               # the other still holds it: the caller reads, then computes unclaimed
        state.waited = waited
        if held:
            with _CLAIMED_LOCK:
                _CLAIMED.add((conversation, key, version))
        try:
            yield state
        finally:
            if state.work is not None:
                handed = True
                _after_claim(state.work, connection, (conversation, key, version) if held else None)
            elif held:
                with _CLAIMED_LOCK:
                    _CLAIMED.discard((conversation, key, version))
    finally:
        if not handed:
            connection.close()


def claimed_here(conversation, key, version) -> bool:
    """Whether this process holds the claim of ``conversation``'s record ``key`` at ``version`` (``claim``)."""
    with _CLAIMED_LOCK:
        return (conversation, key, version) in _CLAIMED


# ---------------------------------------------------------------------------------------------------------------
# The stock reading's vectors of a synced table's targets
# ---------------------------------------------------------------------------------------------------------------

_HELD_VECTORS = set()             # (record key, version, the reader's cache generation) this process has held
_HELD_VECTORS_LOCK = threading.Lock()


def vectors_key(tables) -> str:
    """The key in chat.prepared_table of the stock-reading vectors of the workbook a question reads of ``tables``
    (prepared_workbook: a tab per table, in their order): their contents' (table_key), apart from a preparation's."""
    return hashlib.sha256(("stock-vectors|" + "|".join(table_key(table) for table in tables)).encode("utf-8")).hexdigest()


def vectors_version() -> str:
    """The record format and the deployment's vector source (engine/program/stock.py vector_identity: its name, and how
    an outside source is asked), with a local model's pinned files (weights_manifest.json base_models): vectors of
    another source are encoded again."""
    from engine.program.stock import vector_identity, vector_name
    return _vectors_version(vector_name(), vector_identity())


@functools.cache
def _vectors_version(name: str, identity: str) -> str:
    """vectors_version of the source ``name`` asked as ``identity``, the runtime bundle's manifest read once (as
    workbook_version reads it), where every question's read of a sheet's stored vectors read and parsed it again."""
    from engine.config import DATA_DIR
    manifest = json.loads((Path(DATA_DIR) / "weights_manifest.json").read_text(encoding="utf-8"))
    pinned = json.dumps({"source": identity, "files": manifest.get("base_models", {}).get(name)}, sort_keys=True)
    return f"vectors|{VECTORS_FORMAT}|{hashlib.sha256(pinned.encode('utf-8')).hexdigest()[:16]}"


def vector_record(texts, vectors) -> bytes:
    """The stored form of ``texts`` and their float16 ``vectors``: a JSON head, then the vectors' bytes, compressed."""
    head = json.dumps({"texts": list(texts), "dim": int(vectors.shape[1])}, ensure_ascii=False).encode("utf-8")
    return zlib.compress(len(head).to_bytes(4, "big") + head + np.ascontiguousarray(vectors, dtype=np.float16).tobytes(), 6)


def vector_entries(blob) -> tuple[list[str], np.ndarray]:
    """(texts, float16 vectors) of a stored record (vector_record's inverse)."""
    raw = zlib.decompress(blob)
    size = int.from_bytes(raw[:4], "big")
    head = json.loads(raw[4:4 + size].decode("utf-8"))
    return head["texts"], np.frombuffer(raw[4 + size:], dtype=np.float16).reshape(len(head["texts"]), head["dim"])


def keep_sheet_vectors(tables, conversation) -> int:
    """Encode the stock reading's vectors of the workbook a question reads of ``tables`` (prepared_workbook, compiled
    once, its value targets under one token bound) and keep them for ``conversation``; returns 1 when encoded, 0 when
    already kept or with no conversation. A text a question reads that the workbook did not (a knowledgebase column a
    link reaches) is encoded by the question. Another instance keeping them (its ``claim``) is waited for."""
    if not conversation:
        return 0
    version = vectors_version()
    key = vectors_key(tables)
    if read_stored_records(conversation, [key], version):
        return 0
    with claim(conversation, key, version) as held:
        if held.waited and read_stored_records(conversation, [key], version):
            return 0
        return _encode_sheet_vectors(tables, conversation, key, version)


def _encode_sheet_vectors(tables, conversation, key, version) -> int:
    """keep_sheet_vectors' encoding, under its claim."""
    from engine.program.stock import stock_reader, workbook_texts
    _workbook, prepared = prepared_workbook(tables, conversation)
    reader = stock_reader()
    # A changed upload of the conversation (rows added, a cell fixed) holds most of the texts an earlier upload's
    # vectors hold: those are held first, so only the texts new to this upload are encoded (the stock reader encodes
    # what its cache does not hold). A full encoding was most of a large sheet's re-sync.
    for _earlier, blob in read_records_at(conversation, version).items():
        held_texts, held_vectors = vector_entries(blob)
        reader.hold(held_texts, held_vectors)
    texts, vectors = reader.vectors(workbook_texts(prepared.catalog, prepared.targets))
    if not texts:
        return 0
    store_record(conversation, key, version, vector_record(texts, vectors))
    return 1


def hold_sheet_vectors(tables, database):
    """Before a question's reading, hold in the stock reader the vectors the request's conversation keeps for the
    workbook of its tables (keep_sheet_vectors), each record once per process and reader cache. Outside a served
    request's conversation (``database`` a scratch one, or no conversation), nothing is read.

    A workbook no record keeps at this version has its vectors kept beside the question, in the background
    (``keep_vectors_in_background``): the question encodes them for its reading, the keeping reads them from the
    reader's cache or waits for the question's encoding of them, and a later question on any instance holds them. A
    sheet is kept when it syncs, and a sheet opened again in its conversation does not sync: when the record's format
    changed (VECTORS_FORMAT 1 -> 2, 7fef902a), every one of 62 conversations' first question on each new instance
    encoded its whole workbook again and kept nothing (an existing conversation's 1,443 texts, 60 s of an 87 s answer,
    release gate of 29b597f5, 2026-12-12). Returns the keeping thread, or None."""
    from engine.deterministic.context import current_analysis_context
    from engine.program.stock import stock_reader
    context = current_analysis_context()
    conversation = context.conversation_id if context is not None else None
    if not conversation or not database.served:
        return None
    reader = stock_reader()
    version = vectors_version()
    with _HELD_VECTORS_LOCK:
        wanted = [key for key in (vectors_key(tables),) if (key, version, reader.generation) not in _HELD_VECTORS]
    if not wanted:
        return None
    with request_timing.span("prepare_vectors"):
        records = read_stored_records(conversation, wanted, version)
        key = wanted[0]
        with _HELD_VECTORS_LOCK:
            kept_here = key in _KEEPING_VECTORS
        if not records and not kept_here and not claimed_here(conversation, key, version):
            # Another instance keeping them (the sync's, which keeps them beside the tables) is waited for: its record is
            # read when it ends, while this instance prepares the tables. Kept by this process, the question encodes
            # them beside it, sharing the texts in flight (engine/program/stock.py).
            with claim(conversation, key, version) as held:
                if held.waited:
                    records = read_stored_records(conversation, wanted, version)
        for key, blob in records.items():
            texts, vectors = vector_entries(blob)
            reader.hold(texts, vectors)
            with _HELD_VECTORS_LOCK:
                _HELD_VECTORS.add((key, version, reader.generation))
    return None if records else keep_vectors_in_background(tables, conversation)


_KEEPING_VECTORS = set()          # vectors keys this process is keeping in the background (keep_vectors_in_background)


def keep_vectors_in_background(tables, conversation):
    """``keep_sheet_vectors`` in a thread of its own, at background priority (engine/compute.py), once at a time per
    workbook in a process: what a question starts when no record keeps its workbook's vectors (``hold_sheet_vectors``).
    The thread prints its own ``[timing] prepare`` line, its id the starting request's with ``-vectors`` after it.
    Returns the thread, or None when this process is already keeping them."""
    key = vectors_key(tables)
    with _HELD_VECTORS_LOCK:
        if key in _KEEPING_VECTORS:
            return None
        _KEEPING_VECTORS.add(key)
    rid = f"{request_timing.request_id() or uuid.uuid4().hex[:12]}-vectors"

    def run():
        token = request_timing.begin(rid)
        failed = None
        try:
            with background(), request_timing.span("prepare_vectors_keep"):
                keep_sheet_vectors(tables, conversation)
        except Exception as error:                   # noqa: BLE001 - a later question keeps them
            failed = type(error).__name__
            print(f"[prepared] background vectors skipped: {failed}", flush=True)
        finally:
            with _HELD_VECTORS_LOCK:
                _KEEPING_VECTORS.discard(key)
            request_timing.emit("prepare", tables=len(tables), vectors=1, error=failed)
            request_timing.end(token)

    worker = threading.Thread(target=run, name="keep-vectors", daemon=True)
    worker.start()
    return worker


def prepare_sheets(resolver, tables, conversation, vectors=True):
    """Prepare a conversation's synced tables as their upload does: the workbook a question reads of them, compiled
    once, with the stock reading's vectors of its targets kept (keep_sheet_vectors, in its own thread at background
    priority: keep_vectors_in_background), beside each table's preparation in this thread; returns when both are done.
    A question reads through its tables' links, so it waits for both, and run one after the other the two added up:
    the 2 MB childcare file's sync kept its vectors in 14.4 s (11 s of it the workbook's compile, which needs no model)
    and then prepared its table in 44.7 s, 59.4 s from the file's pick, and its question, asked 30 s after the pick,
    waited 28 s for the rest (release 85ef338f, 2026-12-12). A question that arrives during it waits for the
    preparation in progress rather than starting another, on this instance or another (``claim``). Without
    ``vectors``, each table's preparation alone: what a question starts beside its own first steps
    (engine/knowledge.py _serve)."""
    from engine.request_state import request_scope
    try:
        with request_scope():
            norm, _fks = resolver.ingest(tables)
            keeping = keep_vectors_in_background(norm, conversation) if vectors and conversation else None
            for table in norm:
                preparations().get(resolver, table, conversation)
            if keeping is not None:
                keeping.join()
    finally:
        try:
            resolver.end_request()
        except Exception:                            # noqa: BLE001
            pass


def prepare_sheets_in_background(resolver, tables, conversation, vectors=True):
    """``prepare_sheets`` in a thread of its own: after a conversation's sheets sync, so its first question finds them
    prepared; and, the tables' preparations alone, when a question begins, so they run beside its first steps (the
    workbook's compile, its dates call, the probe) instead of after them. The hospital report's preparations, 64 s
    of its first question at an instance's speed, began only after those 45 s (2026-12-02).

    The worker prints its own ``[timing] prepare`` line. A thread starts in a context of its own, so the spans its
    preparation records (the typing, the Decisions calls, the key head, the words, the vectors) reached no collector:
    91 questions waited on a background preparation from 2026-12-03 to 12-09, 1,354 s in all, and none of it could be
    split. The line's id is the starting request's with ``-prepare`` after it, so the two lines join; a sync opens no
    collector, and its preparation takes a fresh id."""
    rid = f"{request_timing.request_id() or uuid.uuid4().hex[:12]}-prepare"
    handed = len(tables)            # as handed over: the question's serving path appends reference tables to its list

    def run():
        token = request_timing.begin(rid)
        failed = None
        try:
            # A sync's preparation is BACKGROUND model work (engine/compute.py): a question on the instance meanwhile
            # is encoded first, and a text it needs that this work is encoding is raised to the question's
            # (engine/program/stock.py StockReader.encode). A question's own tables' preparation, started beside its first
            # steps, is the question's: its links wait for it.
            with background() if vectors else nullcontext():
                prepare_sheets(resolver, tables, conversation, vectors)
        except Exception as error:                   # noqa: BLE001 - the question prepares instead
            failed = type(error).__name__
            print(f"[prepared] background preparation skipped: {failed}", flush=True)
        finally:
            request_timing.emit("prepare", tables=handed, vectors=int(bool(vectors)), error=failed)
            request_timing.end(token)

    # The planner's modules are first imported here, in the caller's thread. Imported for the first time by this
    # worker and by the question at once (engine.sheet from one end, engine.program from the other, each importing
    # the other's), one thread was handed engine.sheet.model half initialized and a process's first question
    # answered that it could not plan (the release build of a4b1a8da, 2026-12-03).
    try:
        import engine.program.answer  # noqa: F401
        import engine.sheet  # noqa: F401
    except ModuleNotFoundError:     # no stock reader here (the public CI's environment installs no torch): nothing to race on
        pass

    worker = threading.Thread(target=run, name="prepare-sheets", daemon=True)
    worker.start()
    return worker
