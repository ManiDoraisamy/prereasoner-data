"""master.py — per-user MASTER (reference) data: the user's own "world model" for the PRIVATE entities
Wikidata doesn't know (their products, reps, regions, SKUs...). It's stored in a per-user Postgres schema
`m_<hash(sub)>` in the same `world` database as the wikipedia/world schemas, so it persists across ALL of
that user's conversations.

At reasoning time, relevant_tables loads only references connected to the uploaded data by the planner's own
foreign-key detector. Selected references become ordinary typed planner tables, so the existing AST path joins
uploads + private reference data (+ public world data) without a second SQL implementation.

Security mirrors engine.conversations: the user_id is ALWAYS the verified token subject (engine.auth), never
client-supplied. The schema name is DERIVED from it (md5), so a user can only ever read/write their own
master data — there is no client-controlled schema/table path.
"""
from __future__ import annotations

import hashlib
import logging

from engine.pg import _pg
from engine.relations import cells, discover_fks, join_keys, request_memo
from engine.tables import table_from_rows, table_name

MAX_COLS = 64
MAX_ROWS = 50000
MAX_TABLES = 32
MAX_TOTAL_ROWS = 200000
MAX_TABLE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
LOG = logging.getLogger(__name__)


def master_schema(user_id):
    """The per-user master schema name: `m_<32 hex>` (same safe fixed shape as a conversation's `c_<32 hex>`)."""
    if not user_id:
        raise ValueError("verified user id is required")
    return "m_" + hashlib.md5(
        str(user_id).encode("utf-8"), usedforsecurity=False
    ).hexdigest()


def _identifier(name, label="identifier"):
    value = str(name if name is not None else "").strip()
    if not value:
        raise ValueError(f"{label} cannot be empty")
    if "\x00" in value or len(value.encode("utf-8")) > 63:
        raise ValueError(f"{label} must be at most 63 UTF-8 bytes")
    return value


def _qi(name):
    """Quote a validated PostgreSQL identifier without silently truncating it."""
    return '"' + _identifier(name).replace('"', '""') + '"'


def _validated_table(name, columns, rows):
    """Validate and normalize one reference overwrite before the transaction starts."""
    name = _identifier(name, "table name")
    if not isinstance(columns, (list, tuple)) or not isinstance(rows, (list, tuple)):
        raise ValueError("columns and rows must be arrays")
    columns = list(columns or [])
    if not columns:
        raise ValueError("at least one column is required")
    if len(columns) > MAX_COLS:
        raise ValueError(f"reference tables support at most {MAX_COLS} columns")
    columns = [_identifier(column, f"column {index + 1} name") for index, column in enumerate(columns)]
    folded = [column.casefold() for column in columns]
    if len(set(folded)) != len(folded):
        raise ValueError("column names must be unique")
    rows = list(rows or [])
    if len(rows) > MAX_ROWS:
        raise ValueError(f"reference tables support at most {MAX_ROWS} rows")

    normalized = []
    keys = set()
    for index, row in enumerate(rows):
        if not isinstance(row, (list, tuple)):
            raise ValueError(f"row {index + 1} must be an array")
        if len(row) > len(columns):
            raise ValueError(f"row {index + 1} has more values than the declared columns")
        values = list(row) + [None] * (len(columns) - len(row))
        values = [None if value is None or str(value).strip() == "" else str(value).strip() for value in values]
        if not any(value is not None for value in values):
            continue
        if values[0] is None:
            raise ValueError(f"row {index + 1} is missing its {columns[0]} key")
        key = values[0].casefold()
        if key in keys:
            raise ValueError(f"duplicate {columns[0]} key: {values[0]}")
        keys.add(key)
        normalized.append(values)
    return name, columns, normalized


def _ensure_schema(cur, schema):
    cur.execute('CREATE SCHEMA IF NOT EXISTS "%s"' % schema)   # schema is m_<32hex> (derived, injection-safe)


def _cols(cur, schema, table):
    cur.execute("SELECT column_name FROM information_schema.columns "
                "WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position", (schema, table))
    return [r[0] for r in cur.fetchall()]


def _names(cur, schema):
    cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=%s "
                "ORDER BY table_name LIMIT %s", (schema, MAX_TABLES + 1))
    names = [row[0] for row in cur.fetchall()]
    if len(names) > MAX_TABLES:
        raise ValueError(f"reference storage exceeds the {MAX_TABLES}-table limit")
    return names


def _table_bytes(name, columns, rows):
    values = [name, *columns]
    values.extend(value for row in rows for value in row if value is not None)
    return sum(len(str(value).encode("utf-8")) for value in values)


def _load_table(cur, schema, name, row_limit):
    columns = _cols(cur, schema, name)
    if not columns:
        return None
    cur.execute('SELECT * FROM "%s".%s ORDER BY %s LIMIT %%s' %
                (schema, _qi(name), _qi(columns[0])), (row_limit,))
    rows = [["" if value is None else str(value) for value in row] for row in cur.fetchall()]
    return {"name": name, "columns": columns, "rows": rows}


def list_master(user_id):
    """Every master table this user has, with its columns + row count — for the overview / cross-conversation load."""
    sch = master_schema(user_id)
    conn = _pg()
    try:
        cur = conn.cursor()
        _ensure_schema(cur, sch)
        names = _names(cur, sch)
        out = []
        for n in names:
            cols = _cols(cur, sch, n)
            cur.execute('SELECT count(*) FROM "%s".%s' % (sch, _qi(n)))
            out.append({"name": n, "columns": cols, "rows": int(cur.fetchone()[0])})
        conn.commit()
        return out
    finally:
        conn.close()


def get_master(user_id, name):
    """One master table's columns + rows (for editing). None if it doesn't exist. Rows capped for transport."""
    sch = master_schema(user_id)
    conn = _pg()
    try:
        cur = conn.cursor()
        _ensure_schema(cur, sch)
        table = _load_table(cur, sch, str(name or ""), MAX_ROWS)
        if table is None:
            return None
        conn.commit()
        return table
    finally:
        conn.close()


def load_master_tables(user_id, row_limit=MAX_ROWS):
    """Load all references for explicit exports; request-time selection uses the key-only catalog below."""
    sch = master_schema(user_id)
    limit = max(0, min(int(row_limit), MAX_ROWS))
    conn = _pg()
    try:
        cur = conn.cursor()
        _ensure_schema(cur, sch)
        out = [_load_table(cur, sch, name, limit) for name in _names(cur, sch)]
        conn.commit()
        return [table for table in out if table is not None]
    finally:
        conn.close()


def load_master_catalog(user_id):
    """Load table shape plus every join-key value, never every cell, for request-time selection: discovery
    must see the whole key column, since a request's keys can lie anywhere in it."""
    sch = master_schema(user_id)
    connection = _pg()
    try:
        cursor = connection.cursor()
        _ensure_schema(cursor, sch)
        stored = []
        for name in _names(cursor, sch):
            columns = _cols(cursor, sch, name)
            if not columns:
                continue
            cursor.execute('SELECT %s FROM "%s".%s ORDER BY %s LIMIT %%s' %
                           (_qi(columns[0]), sch, _qi(name), _qi(columns[0])), (MAX_ROWS,))
            keys = [["" if row[0] is None else str(row[0])] + [None] * (len(columns) - 1)
                    for row in cursor.fetchall()]
            stored.append({"name": name, "columns": columns, "rows": keys})
        connection.commit()
        return stored
    finally:
        connection.close()


def _joined(edges, working_names, candidate):
    """Whether ``edges`` link a working table to the reference's key, its first column."""
    return any(edge["from_table"] in working_names and edge["to_table"] == candidate["name"]
               and edge["to_col"] == candidate["columns"][0] for edge in edges)


def _case_folded(table):
    return {**table, "rows": [[value.casefold() if isinstance(value, str) else value for value in row]
                              for row in table["rows"]]}


def _named_keys(edges, working, candidate):
    """The reference keys the working tables name: their values in every column linked to its key."""
    tables = {table["name"]: table for table in working}
    named = set()
    for edge in edges:
        if edge["from_table"] in tables and edge["to_table"] == candidate["name"] \
                and edge["to_col"] == candidate["columns"][0]:
            table = tables[edge["from_table"]]
            named.update(join_keys(cells(table, table["columns"].index(edge["from_col"]))))
    named.discard(None)
    return named


def _request_rows(stored_name, name, full, named, row_limit):
    """The saved rows one request reads, as a table under the name it was saved by (``display_name``, what an answer calls
    it) beside its identifier ``name``, and the warning that says what it left out.

    A reference larger than the request budget keeps every row whose key the working tables name, the rows
    a join to it can match, then fills the budget with the others in key order. A key-order prefix dropped
    named rows, and the inner join silently dropped the source rows naming them from every total (release
    review, revision 2, 2026-10-07). A reference naming more rows than the budget is not used at all: a
    partial join would present a partial total as the whole.
    """
    rows = full["rows"]
    if len(rows) <= row_limit:
        return {**table_from_rows(name, full["columns"], rows), "display_name": stored_name}, None
    keys = join_keys(cells(table_from_rows(name, full["columns"][:1], [row[:1] for row in rows]), 0))
    matched = [index for index, key in enumerate(keys) if key in named]
    if len(matched) > row_limit:
        return None, (f'Saved reference "{stored_name}" was not used: your data names {len(matched):,} of its '
                      f'rows and a request reads at most {row_limit:,}.')
    chosen = set(matched)
    chosen.update([index for index in range(len(rows)) if index not in chosen][:row_limit - len(matched)])
    table = {**table_from_rows(name, full["columns"], [rows[index] for index in sorted(chosen)]), "display_name": stored_name}
    left = len(rows) - row_limit
    return table, (f'Saved reference "{stored_name}" has {len(rows):,} rows and a request reads {row_limit:,}: '
                   f'this answer read every row your data names and left out {left:,} other '
                   f'row{"" if left == 1 else "s"}.')


def relevant_tables(user_id, source_tables, limit, row_limit):
    """Return saved references that the production FK graph can join to this request.

    Selection delegates relationship inference to ``discover_fks`` and takes the keys the emitted SQL equality join
    reads (case-sensitive for text: not a key whose values match only once their format or meaning is read, which
    joins only through its mapping). A reference the uploads match only when case or format is set aside is named in a
    warning, found by the same discovery over case-folded copies of the tables. Discovery
    reads every saved key; a reference over the ``row_limit`` budget then keeps the rows the request names
    (``_request_rows``) and says what it left out. Store failures are reported as warnings so an answer is
    never silently presented as reference-aware.

    The discoveries are kept by content across requests (engine/relations.py ``request_memo``): a question's read-ahead
    and its query each ran them, outside any memo, about 4.5 s apiece on a 12,165-row sheet beside an owner's saved
    references, and again on every later question (release gate of 29b597f5, 2026-12-12).
    """
    with request_memo():
        return _relevant_tables(user_id, source_tables, limit, row_limit)


def _relevant_tables(user_id, source_tables, limit, row_limit):
    if limit <= 0:
        return {"tables": [], "warnings": ["Saved references were not used because the request reached the table limit."]}
    try:
        stored = load_master_catalog(user_id)
    except Exception:                                        # noqa: BLE001 - degrade to uploaded data, but disclose it
        LOG.exception("saved reference data could not be loaded")
        return {"tables": [], "warnings": ["Saved reference data was unavailable; the answer used uploaded tables only."]}

    selected = []
    warnings = []
    used_names = {table["name"] for table in source_tables}
    candidates = []
    for full in stored:
        name = table_name(full.get("name"), len(source_tables) + len(candidates))
        if name in used_names:
            continue
        if len(full.get("columns") or []) < 2 or not full.get("rows"):
            continue
        candidate = table_from_rows(name, full["columns"], full["rows"])
        used_names.add(name)
        candidates.append((full["name"], candidate))

    remaining = candidates
    unjoined = []                                            # references no edge reached in the last round
    while remaining and len(selected) < limit:
        working = [*source_tables, *selected]
        working_names = {table["name"] for table in working}
        added, unjoined = [], []
        for stored_name, candidate in remaining:
            edges = [edge for edge in discover_fks([*working, candidate]) if not edge["mapped"]]
            if not _joined(edges, working_names, candidate):
                unjoined.append((stored_name, candidate))
                continue
            try:
                full = get_master(user_id, stored_name)
            except Exception:  # noqa: BLE001 - preserve own-data answer and disclose omission
                LOG.exception("selected reference table could not be loaded")
                warnings.append(
                    f'Saved reference "{stored_name}" was selected but could not be loaded.'
                )
                continue
            if full is None:
                continue
            table, warning = _request_rows(stored_name, candidate["name"], full,
                                           _named_keys(edges, working, candidate), row_limit)
            if warning:
                warnings.append(warning)
            added.append(candidate["name"])
            if table is None:
                continue
            selected.append(table)
            if len(selected) >= limit:
                break
        if not added:
            break
        remaining = [(stored_name, candidate) for stored_name, candidate in remaining
                     if candidate["name"] not in added]

    if unjoined:
        working = [*source_tables, *selected]
        working_names = {table["name"] for table in working}
        folded = discover_fks([*map(_case_folded, working), *(_case_folded(candidate) for _, candidate in unjoined)])
        for stored_name, candidate in sorted(unjoined, key=lambda item: item[0]):
            if _joined(folded, working_names, candidate):
                warnings.append(f'Saved reference "{stored_name}" matched only after text normalization and was not used.')
    return {"tables": selected, "warnings": warnings}


def save_master(user_id, name, columns, rows):
    """Create-or-REPLACE a master table (drop + create + insert — a full overwrite of that reference table).
    All columns are stored as text; the FIRST column is the key that links to the user's data (the join key
    ``relevant_tables`` matches against uploaded columns)."""
    name, columns, rows = _validated_table(name, columns, rows)
    incoming_bytes = _table_bytes(name, columns, rows)
    if incoming_bytes > MAX_TABLE_BYTES:
        raise ValueError(f"one reference table may contain at most {MAX_TABLE_BYTES} UTF-8 bytes")
    sch = master_schema(user_id)
    conn = _pg()
    try:
        try:
            cur = conn.cursor()
            _ensure_schema(cur, sch)
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"master-quota:{sch}",))
            names = _names(cur, sch)
            replacing = name in names
            if not replacing and len(names) >= MAX_TABLES:
                raise ValueError(f"reference storage supports at most {MAX_TABLES} tables")
            existing_rows = 0
            for existing in names:
                if existing == name:
                    continue
                cur.execute('SELECT count(*) FROM "%s".%s' % (sch, _qi(existing)))
                existing_rows += int(cur.fetchone()[0])
            if existing_rows + len(rows) > MAX_TOTAL_ROWS:
                raise ValueError(f"reference storage supports at most {MAX_TOTAL_ROWS} rows in total")
            tq = _qi(name)
            cur.execute('DROP TABLE IF EXISTS "%s".%s' % (sch, tq))
            definitions = [_qi(column) + " text" + (" PRIMARY KEY" if index == 0 else "")
                           for index, column in enumerate(columns)]
            cur.execute('CREATE TABLE "%s".%s (%s)' % (sch, tq, ", ".join(definitions)))
            if rows:
                ph = "(" + ",".join(["%s"] * len(columns)) + ")"
                cur.executemany('INSERT INTO "%s".%s VALUES %s' % (sch, tq, ph), rows)
            cur.execute(
                "SELECT coalesce(sum(pg_total_relation_size((quote_ident(table_schema)||'.'||quote_ident(table_name))::regclass)),0) "
                "FROM information_schema.tables WHERE table_schema=%s",
                (sch,),
            )
            if int(cur.fetchone()[0]) > MAX_TOTAL_BYTES:
                raise ValueError(f"reference storage supports at most {MAX_TOTAL_BYTES} physical bytes")
            conn.commit()
            return {"name": name, "columns": columns, "rows": len(rows)}
        except Exception:
            try:
                conn.rollback()
            except Exception:                                 # noqa: BLE001
                pass
            raise
    finally:
        conn.close()


def delete_master(user_id, name):
    """Drop a master table."""
    sch = master_schema(user_id)
    conn = _pg()
    try:
        cur = conn.cursor()
        _ensure_schema(cur, sch)
        cur.execute('DROP TABLE IF EXISTS "%s".%s' % (sch, _qi(name)))
        conn.commit()
        return {"deleted": name}
    finally:
        conn.close()
