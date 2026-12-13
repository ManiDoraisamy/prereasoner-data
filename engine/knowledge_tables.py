"""The knowledgebase's word tables and its maintenance record, as the request's links read them.

``load_word_tables`` reads each world word table's metadata (engine/data/word_*.json: its key, its columns, its
links), named as the request's links and preparations name them (``WORLD_NAMES``): the place routes of a column
(engine/knowledge_query.py ``_route_table``) and the exchange-rate columns a money link reads
(engine/knowledge_bridges.py). ``KnowledgeTableQuery`` reads the request's database (engine/prepared.py) and the
maintenance catalog's copy it holds (db/sync/schedule.py): an answer that reads a knowledgebase table past its
declared cadence says so (``_table_freshness``).
"""
from __future__ import annotations

import datetime
import json

from engine.config import DATA_DIR

WORD_DIR = DATA_DIR
# The world word tables by the name the request's links and preparations give them: the qid-keyed
# knowledgebase."city" / "country" / "u_s_state" tables (db/sync/build_u_s_state.py), the ECB exchange_rate table,
# and the name-keyed element family. The naming families are documented in docs/notes/naming.md.
WORLD_NAMES = {"word_city": "city", "word_country": "country", "word_state": "u_s_state",
               "word_exchange_rate": "exchange_rate", "word_element": "Elements in the World",
               "word_continent": "Continents in the World"}


def _friendly(t):
    return WORLD_NAMES.get(t, t)


def load_word_tables():
    """{table: its word table's metadata} for every engine/data/word_*.json, each table and link named by
    ``WORLD_NAMES``."""
    out = {}
    for fp in sorted(WORD_DIR.glob("word_*.json")):
        d = json.loads(fp.read_text(encoding="utf-8"))
        d["table"] = _friendly(d["table"])
        if d.get("parent"):
            d["parent"] = _friendly(d["parent"])
        for link in d.get("links", []):
            link["to_table"] = _friendly(link["to_table"])
        out[d["table"]] = d
    return out


class KnowledgeTableQuery:
    """The request's database and the knowledgebase's maintenance record it holds."""

    @staticmethod
    def _database():
        """The request's database (engine/prepared.py); a question is served on one."""
        from engine.prepared import current_database
        database = current_database()
        if database is None:
            raise RuntimeError("questions are served on the request's database")
        return database

    def _table_freshness(self, con, table, as_of):
        """A world table with no per-row updated_at is judged from the maintenance catalog instead of passing
        silently. The request's database holds the catalog as the knowledgebase recorded it when this instance
        last read it (engine/prepared.py, at most a minute old).

        Only two things are worth saying: the table is past its declared cadence, or nobody declared it. A table
        declared on-demand (cadence NULL) is an intentional, recorded state — warning about that on every geo query
        would be noise, not disclosure."""
        if not self._database().has_table("schedule", "knowledgebase"):
            return []                             # un-migrated database: say nothing, invent nothing
        row = con.execute('SELECT cadence_hours, last_refreshed_at FROM knowledgebase."schedule" '
                          'WHERE table_name = ?', (table,)).fetchone()
        if row is None:
            return [f"freshness: world table '{table}' has no maintenance record — "
                    f"declare it in db/sync/schedule.py:CATALOG"]
        cadence, last = row
        if cadence is None:
            return []
        if last is None:
            return [f"freshness: '{table}' is scheduled every {cadence}h but has never recorded a refresh"]
        stamp = str(last)[:10]
        overdue_h = self._days(stamp, as_of) * 24
        if overdue_h > cadence:
            return [f"freshness: '{table}' last refreshed {stamp}, {int(overdue_h)}h before the "
                    f"as-of date {as_of} and past its {cadence}h cadence — may be stale"]
        return []

    @staticmethod
    def _days(a, b):
        """days from a to b (positive when a is BEFORE b, i.e. record `a` is older than the as-of `b`)."""
        try:
            return (datetime.date.fromisoformat(str(b)[:10]) - datetime.date.fromisoformat(str(a)[:10])).days
        except Exception:
            return 0
