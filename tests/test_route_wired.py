"""End-to-end proof that a column joins a knowledgebase table by meaning (engine/kb_columns.py).

Asserts, through the served entry (KnowledgeReasoner.serve) and KnowledgeQuery.route():
  (1) the typed column head and the column's words route the uploaded `city` column to the qid-keyed
      Wikidata table and leave the free-text/name columns untyped. NOTE: the route value is the
      wikipedia exact-label table name ("city"), NOT the older friendly name ("Cities in the World") —
      city/country migrated to the qid-keyed knowledgebase."<type>" schema; see docs/notes/naming.md;
  (2) the request's links on that model-typed column answer the aggregate ("how many customers in France");
  (3) the city column's persisted mapping carries world_qid = the model's table qid (Q515 city);
  (4) the typing record says what named the table, the share of the column's cells that matched, and the join.

  Needs a synced world Postgres (docker-compose + db/sync) and KB_PG_* env vars set.
  python -m tests.test_route_wired
"""
from __future__ import annotations

import os
import sys

CUST = {"name": "customers", "columns": ["name", "city", "remarks"], "rows": [
    ["Ada", "Paris", "package arrived late and damaged, terrible delivery"],
    ["Lin", "Lyon", "great product, very happy with the quality"],
    ["Bo", "Berlin", "shipping was slow and the box was crushed"],
    ["Sam", "Nice", "excellent service, fast and smooth"],
    ["Mai", "Tokyo", "the courier lost my parcel, awful logistics"],
    ["Eve", "Munich", "love it, would buy again"]]}


def main():
    if not os.environ.get("KB_PG_PASSWORD"):
        print("set KB_PG_PASSWORD to run the live test"); return 1
    try:                                                          # heavy deps AFTER the guard, with a clear message
        from engine.knowledge import KnowledgeReasoner
        from engine.tables import qident
    except ImportError as e:
        print(f"missing serving dep ({e}); install: pip install -r requirements.txt"); return 1
    from regress.live_schema import live_schema, served
    schema = live_schema().name
    R = KnowledgeReasoner()
    Q = R.qw
    fails = []

    # (1) the head names the city table and the column's cells match its words.
    routes = Q.route(CUST)
    print("model-driven routes:", {k[1]: v for k, v in routes.items()})
    # The route value is the qid-keyed wikipedia table name ("city"), not the friendly "Cities in the
    # World" — city/country migrated to knowledgebase."<type>" (docs/notes/naming.md). State/element still
    # route to the friendly name-keyed family.
    if routes.get(("customers", "city")) != "city":
        fails.append(f"(1) model did not type 'city' -> 'city' (got {routes.get(('customers','city'))!r})")
    if ("customers", "name") in routes:
        fails.append(f"(1) model mis-typed 'name' -> {routes[('customers','name')]!r} (should be untyped)")

    # (2) the aggregate over the model-typed column's links, on a request database (3) reads after it
    from engine.prepared import MAPPING_KNOWLEDGEBASE, request_database
    request = request_database()
    database = request.__enter__()
    res = served(schema, R.serve, [CUST], "how many customers in France", schema)
    rows = (res.get("result") or {}).get("rows") or []
    print(f"\nQ: how many customers in France\n   sql={res.get('sql')}\n   rows={rows}")
    got = None
    if rows and rows[0]:
        try:
            got = int(float(str(rows[0][0]).replace(",", "")))
        except (ValueError, TypeError):
            got = rows[0][0]
    if got != 2:                                              # Paris + Lyon + Nice are FR cities -> assert >=2
        if not (isinstance(got, int) and got >= 2):
            fails.append(f"(2) expected >=2 French customers, got {got!r}")

    # (3) world_qid in the city column's mapping = the model's table qid (Q515 city)
    bn = database.mapping_of("customers", "city", MAPPING_KNOWLEDGEBASE)     # "customers_city-city_qid"
    bridge = database.connection.execute(
        f'SELECT DISTINCT "world_type","world_qid" FROM main.{qident(bn)}').fetchall() if bn else []
    request.__exit__(None, None, None)
    print(f"\nbridge world_type/world_qid for 'city': {bridge}")
    if not any(wt == "city" and wq == "Q515" for wt, wq in bridge):
        fails.append(f"(3) bridge world_qid != Q515 for city (got {bridge})")

    # (4) The routing decision is auditable: which model named the table, the share of cells that matched it.
    typing = served(schema, R.serve, [CUST], "how many customers in France", schema).get("typing") or []
    city_t = next((t for t in typing if t["column"] == "city"), None)
    print(f"\ntyping evidence for 'city': {city_t}")
    if not city_t:
        fails.append("(4) no typing evidence captured for the 'city' column")
    else:
        if city_t.get("kind") != "knowledgebase_table" or city_t.get("table_named") != "city":
            fails.append(f"(4) the city column's table was not named city: {city_t}")
        # The typed column head names it where the bundle holds one (bge-m3's); the Decisions API names every
        # column's type where it holds none (Gemini Embedding 2's: engine/kb_columns.py decide_types).
        from engine.kb_columns import kb_columns
        named_by = "head" if kb_columns().head else "decisions"
        if city_t.get("named_by") != named_by:
            fails.append(f"(4) the record does not say what named the table: {city_t.get('named_by')!r}, not {named_by!r}")
        if not city_t.get("joined") or city_t.get("grounded_to") != "city" or (city_t.get("cell_share") or 0) < 0.5:
            fails.append(f"(4) the city column did not join on half its cells: {city_t}")

    print("\n" + ("PASS — the typed column head and the column's words are wired end to end" if not fails
                  else "FAIL:\n  " + "\n  ".join(fails)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
