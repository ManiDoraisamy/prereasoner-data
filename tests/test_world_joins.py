"""THOROUGH join coverage over EVERY independently-routable synced world table. The knowledgebase-table head and
the column's words (engine/kb_columns.py) join the uploaded column to its world table; the planner joins it + filters/aggregates by a WORLD attribute
the upload never had.

The independently-routed joins, with the world-table name each column routes to (all qid-keyed now; see
docs/notes/naming.md). city/country use the exact-label knowledgebase."<type>" tables; u_s_state uses the
aggregate qid-keyed knowledgebase."u_s_state" (built by db/sync/build_u_s_state.py) — name-join, but country/continent
are qid FKs so the filter is exact:
  city      -> "city"       (knowledgebase.city;    filter by country / continent)
  country   -> "country"    (knowledgebase.country; filter by continent)
  u_s_state -> "u_s_state"  (knowledgebase.u_s_state; filter by country — Lombardy/Sicily in Italy)
Runs against the LIVE world Postgres on the consolidated single-model path.

  Needs a synced world Postgres (docker-compose + db/sync) and KB_PG_* env vars set.
  python -m tests.test_world_joins
"""
from __future__ import annotations

import os
import sys

CITY = {"name": "s", "columns": ["city", "amount"],
        "rows": [["Paris", 100], ["Lyon", 80], ["Berlin", 50], ["Nice", 40], ["Tokyo", 30]]}
COUNTRY = {"name": "s", "columns": ["country", "amount"],
           "rows": [["France", 100], ["Germany", 50], ["Japan", 80], ["Brazil", 40]]}
STATE = {"name": "s", "columns": ["state", "amount"],
         "rows": [["Lombardy", 100], ["Bavaria", 50], ["Texas", 80], ["Sicily", 30]]}

# (label, table, expected_table, question, expected_scalar)
# expected_table = the world-table name the column routes to. city/country use the qid-keyed knowledgebase
# exact-label names ("city"/"country"); u_s_state is the aggregate qid-keyed projection (docs/notes/naming.md).
CASES = [
    ("city->city (country filter)",       CITY,    "city",                "total amount in France",   220),  # Paris+Lyon+Nice
    ("city->city (continent filter)",     CITY,    "city",                "total amount in Europe",   270),  # +Berlin, -Tokyo
    ("city->city (Asia)",                 CITY,    "city",                "total amount in Asia",      30),  # Tokyo
    ("country->country (continent)",      COUNTRY, "country",             "total amount in Asia",      80),  # Japan
    ("country->country (Europe)",         COUNTRY, "country",             "total amount in Europe",   150),  # France+Germany
    ("u_s_state->u_s_state (country)",     STATE,   "u_s_state",           "total amount in Italy",    130),  # Lombardy+Sicily
]


def _scalar(res):
    rows = (res or {}).get("result", {}).get("rows") or []
    if rows and rows[0]:
        try:
            return int(float(str(rows[0][0]).replace(",", "")))
        except (ValueError, TypeError):
            return rows[0][0]
    return None


def main():
    if not os.environ.get("KB_PG_PASSWORD"):
        print("set KB_PG_PASSWORD to run"); return 1
    from engine.knowledge_query import KnowledgeQuery
    Q = KnowledgeQuery()
    from regress.live_schema import live_schema, served
    schema = live_schema().name
    npass = 0
    for label, tbl, exp_table, q, exp in CASES:
        routes = Q.route(tbl)
        routed = routes.get((tbl["name"], tbl["columns"][0]))
        res = served(schema, Q.serve, [tbl], q, schema=schema)
        got = _scalar(res)
        ok_route = routed == exp_table
        ok_val = got == exp and not res.get("clarify")
        ok = ok_route and ok_val
        npass += ok
        print(f"  {'OK ' if ok else 'XX '} {label:34s} route={routed!s:24s} {q!r} -> {got} (exp {exp})"
              + ("" if not res.get("clarify") else " [CLARIFY!]"))
    print(f"\n==== {npass}/{len(CASES)} world-table joins pass ====")
    return 1 if npass < len(CASES) else 0


if __name__ == "__main__":
    sys.exit(main())
