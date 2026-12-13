"""Which knowledgebase entity each cell of a request table names, read once per version of the table.

``_city_matches`` and ``_name_matches`` take each cell's knowledgebase word of the column's table (engine/kb_columns.py
``match``: by meaning, else the Decisions API's choice among its nearest), and the sheet alone decides which entity a
cell names (``_city_pairs``; ``_city_disamb_pairs`` where a column of its row names the city's country or region).
The request's links (engine/knowledge_bridges.py) persist these pairs as each column's mapping in the request's
database. The question never chooses an entity: it is read by the own-data path over the workbook the links connect.
"""
from __future__ import annotations
import time

import psycopg2

from engine import request_timing
from engine.pg import _pg
from engine.request_state import RequestLocal
from engine.embeddings import same_name
from engine.prepared import current_database, knowledge

# QID-keyed table (exact Wikidata label) -> the `type` its rows carry in knowledgebase."words" (cell-side bridge resolution).
# The tables are the qid-keyed knowledgebase."city"/"country" (via WORLD_NAMES); the planner resolves both the cell
# bridge and the filter to QIDS, so every world join + filter is qid PK/FK.
# Route value -> the `type` its cells carry in knowledgebase."words" (for cell-side bridge resolution).
# city/country use the qid-keyed knowledgebase."<type>" tables; u_s_state uses the aggregate qid-keyed
# knowledgebase."u_s_state" (its cells resolve as type='state'; see db/sync/build_u_s_state.py). element/etc. remain
# on the friendly name-keyed family. See docs/notes/naming.md. Route values are the logical world-table names a column
# joins (engine/knowledge_query.py ``_route_table``).
WORLD_TABLE_TYPE = {"city": "city", "country": "country", "u_s_state": "state",
                    "Elements in the World": "element"}
TYPE_TO_FRIENDLY = {v: k for k, v in WORLD_TABLE_TYPE.items()}   # state -> u_s_state; element -> friendly view
# A request's resolution connection is checked with one round trip before reuse once it has been idle
# this long. The managed Cloud SQL connection drops idle connections: all five production failures
# (`world request failed: OperationalError`, 2026-08-30..09-25) came 5-57 s after the connector
# refreshed its certificate (cloudsql.instances.connect), 8 s to 41 min after the connection's last
# successful use, when one connection served every request. psycopg2 reports a connection closed only
# after a statement fails on it. A request idle for longer than this (reading a question, a long pool
# run) is checked, while statements milliseconds apart are not.
RCONN_IDLE_CHECK_S = 1.0


def city_of(candidates):
    """The city a cell names, of the cities its city name names (``EntityQuery._city_matches``: [[qid, country name,
    is_primary, population, cosine], ...]): the name's primary city, then the most populous. Serving's pick when the sheet
    has no country column (``_city_pairs``), and the SemTab measurement's (regress/run_semtab.py)."""
    return sorted(candidates, key=lambda c: (c[2], c[3]), reverse=True)[0][0]


class EntityQuery:
    """The request's knowledgebase connection, its memo of shared-knowledge reads, and the cell resolvers a table's
    preparation reads (engine/knowledge_query.py ``prepare_table``)."""

    # Per request, as concurrent questions share this object (engine/request_state.py): the request's
    # resolution connection, when _rconn last handed it out (the idle clock for its liveness check) and its
    # shared-knowledge memo.
    _rcn = RequestLocal()
    _rcn_used = RequestLocal()
    _kb_memo = RequestLocal()

    def _rconn(self):
        # The connection a table's preparation reads the knowledgebase on (engine/prepared.py). AUTOCOMMIT: it issues
        # many independent read SELECTs, and an implicit transaction left "idle in transaction" would hold read locks
        # on knowledgebase."words" for as long as the preparation runs.
        now = time.monotonic()
        last_used = getattr(self, "_rcn_used", None)
        if (self._rcn is not None and not self._rcn.closed and last_used is not None
                and now - last_used > RCONN_IDLE_CHECK_S):
            try:
                with self._rcn.cursor() as cur:
                    cur.execute("SELECT 1")
            except (psycopg2.OperationalError, psycopg2.InterfaceError):
                self._rcn.close()                                # dropped between requests
                with request_timing.span("pg_stale_reconnect"):  # the request's [timing] line shows it
                    self._open_rconn()
        if self._rcn is None or self._rcn.closed:
            self._open_rconn()
        self._rcn_used = now
        return self._rcn

    def _open_rconn(self):
        self._rcn = _pg()
        self._rcn.autocommit = True

    def end_request(self):
        """Close the resolution connection this request opened."""
        connection, self._rcn = self._rcn, None
        if connection is not None and not connection.closed:
            connection.close()

    # ---- request-scoped memo for shared-knowledge reads ----
    def begin_request(self):
        """Open a fresh request-scoped memo for `_kb_rows`. Called once per serve request by the ONE
        production entry (engine.knowledge.KnowledgeReasoner.serve), so identical lookups within a
        request — the routing pass and the delegate pass both resolving the same columns, the non-geo
        scan re-classifying the same cells — hit Postgres once. Measured before this existed: the
        three hot `words` lookup shapes ran 2-4x each per request with identical parameters, 5.8s of
        a 6.6s server-side total. The memo holds only read results from shared knowledgebase tables,
        which change solely via offline sync — never uploaded data or per-conversation state — so
        within one request a repeat is exact."""
        self._kb_memo = {}

    def _kb_rows(self, sql, params=()):
        """Execute a read-only shared-knowledge lookup, memoized for the current request.

        Keyed on the full (sql, params) tuple: only a byte-identical repeat reuses rows, so this
        cannot change any answer. Outside a request (no `begin_request`) it is an uncached
        passthrough. Do NOT route conversation-schema or bridge reads through this — those tables
        are written mid-request."""
        memo = getattr(self, "_kb_memo", None)
        key = (sql, tuple(tuple(p) if isinstance(p, list) else p for p in params))
        if memo is not None and key in memo:
            return memo[key]
        cur = self._rconn().cursor()
        cur.execute(sql, params)
        rows = cur.fetchall()
        if memo is not None:
            memo[key] = rows
        return rows

    # Preparation reads the knowledgebase once per table version (engine/prepared.py); a question picks.

    @staticmethod
    def _cells(table, column):
        """The distinct non-empty cells of ``column``, as text."""
        index = table["columns"].index(column)
        return sorted({str(row[index]) for row in table["rows"]
                       if index < len(row) and row[index] not in (None, "")})

    def _nearest_rows(self, cells, wtype, fields):
        """Each cell's word of ``wtype`` (engine/kb_columns.py ``match``: its nearest by meaning, else the Decisions
        API's choice among its nearest) and the knowledgebase rows that word's own surface names: ({cell: (surface,
        cosine)}, {surface: [row, ...]}), each row ``fields`` of knowledgebase."words", in the order of its qid then id.
        Read at preparation."""
        from engine.kb_columns import kb_columns
        reader = kb_columns()
        matched = reader.match(cells, wtype)
        surfaces = sorted({surface for surface, _sim in matched.values()})
        rows = {}
        if surfaces:
            cursor = self._rconn().cursor()
            cursor.execute(f'SELECT surface, {fields} FROM knowledgebase."words" WHERE type=%s AND norm = ANY(%s) '  # nosec B608: callers' constant columns
                           "AND surface = ANY(%s) ORDER BY surface, qid, id",
                           (wtype, reader.norms(wtype, surfaces), surfaces))
            for surface, *row in cursor.fetchall():
                rows.setdefault(surface, []).append(row)
        return matched, rows

    def _city_matches(self, cells):
        """Every city each cell can name, and the city names the cells matched with the cities each names: ({cell:
        [[qid, country name, is_primary, population, cosine], ...]}, {name: [qid, ...]}). A cell names the cities its
        city name names (``_nearest_rows``: 'Bombay' and 'Mumbaï' reach Mumbai, a misspelling the name it misspells),
        and ``_city_pairs`` picks one. A city is the name's primary city only under its own name: the knowledgebase
        marks the most populous place of a canonical name primary, and its alias rows carry the mark, so London was the
        primary city of 'Augusta' (SemTab's Tough Tables, 2026-12-01). Read at preparation."""
        matched, rows = self._nearest_rows(cells, "city", "qid, canon_country, is_primary, (props->>'population')::bigint, canonical")
        out = {}
        for cell, (surface, sim) in matched.items():
            seen, found = set(), []
            for qid, country, primary, population, canonical in rows.get(surface, ()):
                if qid and qid not in seen:
                    seen.add(qid)
                    own = same_name(canonical, surface)
                    found.append([qid, country, bool(primary) and own, int(population or 0), round(sim, 4)])
            if found:
                out[cell] = found
        named = {surface: sorted({row[0] for row in rows.get(surface, ()) if row[0]}) for surface, _sim in matched.values()}
        return out, {surface: qids for surface, qids in sorted(named.items()) if qids}

    def _name_matches(self, cells, wtype):
        """The entity of ``wtype`` each cell names: {cell: canonical name}, the canonical name of the cell's word of that
        type (``_nearest_rows``); a word two entities share names the one whose own name it is, then the primary one.
        Read at preparation."""
        matched, rows = self._nearest_rows(cells, wtype, "canonical, is_primary")
        out = {}
        for cell, (surface, _sim) in matched.items():
            found = [((not same_name(canonical, surface), not primary), canonical)
                     for canonical, primary in rows.get(surface, ()) if canonical]
            if found:
                out[cell] = min(found, key=lambda item: item[0])[1]
        return out

    def _city_pairs(self, norm, mtab, route_col):
        """Each uploaded city cell's city: [(cell, qid)]: of the cities its nearest city name names (``_city_matches``),
        the name's primary city, then the most populous. A cell matching no city has no pair
        (excluded, like a failed join). A sheet with a country column separates its namesakes row by row
        (``_city_disamb_pairs``).

        The question never chooses. A country it names filters the rows; it is no evidence of which city a cell
        names, and reading 'London' as London, Kentucky under 'in the United States' would let every namesake pass
        the filter (tests.test_question_families: "total amount in the United States in euros")."""
        t = next((x for x in norm if x["name"] == mtab), None)
        if not t or route_col not in t["columns"]:
            return []
        matches = self._prepared(t).columns.get(route_col, {}).get("cells", {})
        return [(cell, city_of(matches[cell])) for cell in self._cells(t, route_col) if matches.get(cell)]

    def _name_pairs(self, norm, mtab, route_col):
        """Each uploaded cell's entity of the column's world type: [(cell, canonical name)]; a cell matching none
        keeps its own text (the old lower()=lower() join)."""
        t = next((x for x in norm if x["name"] == mtab), None)
        if not t or route_col not in t["columns"]:
            return []
        matches = self._prepared(t).columns.get(route_col, {}).get("cells", {})
        return [(cell, matches.get(cell) or cell) for cell in self._cells(t, route_col)]

    def context_column(self, norm, mtab, route_col):
        """The column of ``mtab`` whose cells name, row by row, an entity of the knowledgebase row of each city
        ``route_col`` names (its preparation's ``context``, engine/knowledge_query.py ``_row_context``), or None."""
        t = next((x for x in norm if x["name"] == mtab), None)
        if not t or route_col not in t["columns"]:
            return None
        return (self._prepared(t).columns.get(route_col, {}).get("context") or {}).get("column")

    def _city_disamb_pairs(self, norm, mtab, route_col, disamb_col):
        """Same-name cities separated row by row by the column of their row that names their country or region
        (``context_column``): [((cell, the row's cell), qid)], each pair the city whose knowledgebase row names the
        entity the row's cell names (its preparation's ``context`` pairs), so the join pins both the city cell and its
        row's cell. A sheet of 'Birmingham' beside 'United States' names Birmingham, Alabama."""
        t = next((x for x in norm if x["name"] == mtab), None)
        if not t or route_col not in t["columns"] or disamb_col not in t["columns"]:
            return []
        context = self._prepared(t).columns.get(route_col, {}).get("context") or {}
        if context.get("column") != disamb_col:
            return []
        return [((cell, ctx), qid) for cell, ctx, qid in context.get("pairs", ())]

    def _qid_labels(self, qids):
        """qid -> canonical label (the qid->canonical index of knowledgebase."words"; knowledgebase."types" holds
        only the taxonomy, not entity labels). Returns {} on a lookup miss so callers degrade to showing the qid.

        A qid can carry more than one canonical row: a later sync added "Czech Republic" beside the source's
        "Czechia" (Q213) and "People's Republic of China" beside "China" (Q148). The label is the primary row's,
        then the one the source record names itself, then the earliest: building the map from every row let
        the row order decide, and the world answer said "Czech Republic" where compose said "Czechia"
        (2026-10-02). This is the one qid label source (engine.prepared.read_labels); every trail and answer reads
        it, through the request's database and the instance's cache."""
        try:
            return knowledge().labels(qids, current_database())
        except Exception as e:                                    # noqa: BLE001 — leave qids as-is on a lookup miss
            print(f"[entities] qid_to_label_failed error={type(e).__name__}", flush=True)
            return {}
