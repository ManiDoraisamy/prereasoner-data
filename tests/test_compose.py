"""Deterministic, infra-free unit tests for the ComposeEngine view-stack reasoner.

Runs ComposeEngine(reader=None) — the encoder-free regex/value-matching fallback — over synthetic tables, so there
is NO Postgres, NO model load, and NO API key. Focus: the PLAIN input-column value filter ('total amount in Chennai'
-> WHERE city='Chennai', no world model) added alongside the world-attribute filter, plus guards that it doesn't
fire spuriously or regress the world path.

Run:  python -m tests.test_compose
"""
from __future__ import annotations

import sqlite3
import sys
from decimal import Decimal

from engine.compose import ComposeEngine
from engine.joins import discover_fks, join_plan
from engine.knowledge_query import content_words, semantic_predicate, verify_nonempty
from engine.numeric import register_sqlite_decimal
from engine.primitives import filter_view


ORDERS = {"name": "orders", "columns": ["city", "amount"],
          "rows": [["Paris", 100], ["Lyon", 80], ["Chennai", 90], ["Chennai", 60]]}
# The world-meaning table ComposeEngine joins: geo value (col 0) -> attributes (country, ...).
WORLD = {"name": "knowledgebase facts", "columns": ["city", "country"],
         "rows": [["Paris", "France"], ["Lyon", "France"], ["Chennai", "India"]]}

# A STRING foreign key (the sample demo): orders.customer holds a NAME, not a number, and references
# customers.name. The amount lives in orders; the city (needed for the world query) lives in customers.
CUSTOMERS = {"name": "customers", "columns": ["customer ID", "name", "city"],
             "rows": [[1, "Holmes", "London"], [2, "Clouseau", "Paris"], [3, "Lupin", "Paris"]]}
ORDERS_FK = {"name": "orders", "columns": ["order ID", "customer", "ordered", "amount"],
             "rows": [[101, "Holmes", "Pipe", 100], [102, "Clouseau", "Coat", 310],
                      [103, "Lupin", "Hat", 180], [104, "Holmes", "Cap", 20]]}
WORLD2 = {"name": "knowledgebase facts", "columns": ["city", "country"],
          "rows": [["London", "UK"], ["Paris", "France"]]}


def _run(question, world=WORLD, tables=(ORDERS,)):
    return ComposeEngine(reader=None).run([dict(t) for t in tables], question, world=world)


# Cities with their sales, and the populations the knowledgebase lookup supplies for them: Tokyo, Osaka and
# Nagoya have over 1,000,000 people, Lyon and Marseille do not.
CITY_SALES = {"name": "s", "columns": ["city", "sales"],
              "rows": [["Tokyo", 100], ["Osaka", 200], ["Nagoya", 50], ["Lyon", 30], ["Marseille", 40]]}
CITY_ORDERS = {"name": "c", "columns": ["city", "orders"],
               "rows": [["Tokyo", 1], ["Osaka", 1], ["Nagoya", 1], ["Lyon", 1], ["Marseille", 1]]}
CITY_WORLD = {"name": "knowledgebase facts", "columns": ["city", "country", "population"],
              "rows": [["Tokyo", "Japan", 14264798], ["Osaka", "Japan", 2751862], ["Nagoya", "Japan", 2326844],
                       ["Lyon", "France", 519127], ["Marseille", "France", 886040]]}


def _steps(run):
    return [(step["op"], step.get("conds", step.get("by"))) for step in run["bindings"]["steps"]]


def test_named_input_value_filters_directly_without_world_model():
    # 'in Chennai' is a value that already lives in the city column -> filter city='Chennai' DIRECTLY. No world
    # join/filter needed (the whole point: the value is in the upload). Chennai rows = 90 + 60 = 150.
    r = _run("total amount in Chennai", world=None)
    assert r["plan"] == ["filter", "group_agg"], r["plan"]
    assert r["answer"]["rows"] == [[150.0]], r["answer"]


def test_named_input_value_filters_even_when_world_available():
    # Same query WITH a world table present: still a plain city filter (NOT a spurious world join), still 150.
    r = _run("total amount in Chennai")
    assert r["plan"] == ["filter", "group_agg"], r["plan"]
    assert r["answer"]["rows"] == [[150.0]], r["answer"]


def test_regression_the_named_filter_is_not_dropped():
    # Before the fix, 'total amount in Chennai' bound NO filter and summed EVERY row (100+80+90+60=330). Assert the
    # constraint is honored now: the answer is Chennai's 150, never the grand total 330.
    r = _run("total amount in Chennai", world=None)
    assert r["answer"]["rows"] != [[330.0]], "the 'in Chennai' filter was dropped -> summed all rows"


def test_headers_that_differ_only_by_case_or_are_blank_still_load():
    """SQLite's column names ignore case: a real export holds "business" and "Business", and blank headers. Loading it
    raised, which the composer read as this path not applying, for every question on that sheet (2026-10-30)."""
    messy = {"name": "export", "columns": ["city", "Amount", "amount", "", ""],
             "rows": [["Paris", 100, 1, "x", "y"], ["Lyon", 80, 2, "x", "y"], ["Chennai", 90, 3, "x", "y"]]}
    result = _run("total Amount in Chennai", world=None, tables=(messy,))
    assert result["answer"]["rows"] == [[90]], result["answer"]


def test_country_still_uses_the_world_path_unchanged():
    # 'France' is NOT a value in the city column, so the plain filter must NOT fire; the world path resolves the
    # cities to their country and filters there. Plan is the world stack, France total = Paris 100 + Lyon 80 = 180.
    r = _run("total amount in France")
    assert r["plan"] == ["world_join", "world_filter", "group_agg"], r["plan"]
    assert r["answer"]["rows"] == [[180.0]], r["answer"]


def test_no_named_value_does_not_invent_a_filter():
    # A bare aggregate names no value -> NO filter step, grand total over all rows (330).
    r = _run("total amount", world=None)
    assert r["plan"] == ["group_agg"], r["plan"]
    assert r["answer"]["rows"] == [[330.0]], r["answer"]


def test_structural_query_word_never_self_matches_a_cell():
    # A summary-style 'Total' cell must not let the word 'total' in 'total amount' filter on itself (the _VALUE_STOP
    # guard). Expect the grand total across BOTH rows (5+7=12), not a filter on kind='Total'.
    t = {"name": "t", "columns": ["kind", "amount"], "rows": [["Total", 5], ["Line", 7]]}
    r = _run("total amount", world=None, tables=(t,))
    assert "filter" not in r["plan"], r["plan"]
    assert r["answer"]["rows"] == [[12.0]], r["answer"]


def test_deterministic_across_repeated_runs():
    a = _run("total amount in Chennai", world=None)
    b = _run("total amount in Chennai", world=None)
    assert a["plan"] == b["plan"] and a["answer"] == b["answer"]


def test_string_column_is_discovered_as_a_foreign_key():
    # A foreign key is a referential INCLUSION, not a numeric type. orders.customer (a NAME) is included in
    # the unique customers.name key, so it IS a foreign key despite the column names differing. The compose
    # detector must agree with the AST planner here (one shared detector) — it did NOT before this fix.
    fks = discover_fks([CUSTOMERS, ORDERS_FK])
    assert ("orders", "customer", "customers", "name") in fks, fks


def test_string_fk_joins_uploaded_tables_for_a_world_query():
    # The demo: 'total amount in France' needs orders.amount JOINED to customers.city, then city -> country.
    # With the string FK joined, the base carries amount+city and France = Paris = Clouseau 310 + Lupin 180 = 490.
    # If the FK were dropped (the old bug), orders alone has no city -> no world join -> the wrong grand total.
    r = ComposeEngine(reader=None).run([dict(CUSTOMERS), dict(ORDERS_FK)], "total amount in France", world=dict(WORLD2))
    assert r["plan"][0] == "join", r["plan"]                     # the FK join happened (table not dropped)
    assert "world_join" in r["plan"] and "world_filter" in r["plan"], r["plan"]
    assert r["answer"]["rows"] == [[490.0]], r["answer"]         # amount survived the join AND the world filter


def test_non_unique_parent_is_not_a_spurious_foreign_key():
    # The guard against 'any two tables that share string values join': a candidate parent column that REPEATS
    # is not a unique key, so it is NOT an FK target even under full value inclusion. No key -> no join.
    a = {"name": "a", "columns": ["tag", "amount"], "rows": [["x", 1], ["y", 2], ["x", 3]]}
    b = {"name": "b", "columns": ["tag", "note"], "rows": [["x", "p"], ["y", "q"], ["x", "r"]]}  # tag repeats
    assert discover_fks([a, b]) == [], discover_fks([a, b])
    assert join_plan([a, b], discover_fks([a, b])) is None


def test_values_inside_an_unrelated_key_are_no_key_by_inclusion_alone():
    """A repeating measure, flag or category whose few values fall inside an unrelated unique key (adversarial
    verification): the key head alone takes none of them as a key (each under its threshold, however fully its values
    are included), and leaves each to the Decisions API's closed question, which reads the tables (engine/relations.py
    decide_keys). On tables this small, six rows of 1 to 3 inside ids 1 to 4, neither the head (0.92) nor the API
    (0.75, recorded) tells the quantity from a warehouse id: the old name rule rejected it, and on Spider's and BIRD's
    held-out databases it found fewer keys and more wrong ones (DECISIONS.md, 2026-11-30)."""
    from engine.relations import ASK_FLOOR, VALUE_FLOOR, key_head, key_probabilities
    measure = {"name": "order_items", "columns": ["item_id", "qty"],
               "rows": [[1, 1], [2, 2], [3, 3], [4, 2], [5, 1], [6, 3]]}       # qty (a measure) subset of wh_id 1..4
    warehouse = {"name": "warehouse", "columns": ["wh_id", "location"], "rows": [[1, "n"], [2, "s"], [3, "e"], [4, "w"]]}
    flag = {"name": "users", "columns": ["user_id", "is_active"], "rows": [[1, 1], [2, 0], [3, 1], [4, 1], [5, 0]]}
    bit = {"name": "bit_lookup", "columns": ["bit_id", "meaning"], "rows": [[0, "off"], [1, "on"]]}   # 0/1 flag ⊆ {0,1}
    cat = {"name": "tickets", "columns": ["ticket_id", "severity"],
           "rows": [["t1", "Low"], ["t2", "High"], ["t3", "High"], ["t4", "Med"]]}                    # categorical ⊆ level
    pri = {"name": "priorities", "columns": ["level", "sla"], "rows": [["Low", 72], ["Med", 24], ["High", 4]]}
    for tables, pair in (([measure, warehouse], ("order_items", "qty", "warehouse", "wh_id")),
                         ([flag, bit], ("users", "is_active", "bit_lookup", "bit_id")),
                         ([cat, pri], ("tickets", "severity", "priorities", "level"))):
        held = key_probabilities(tables)
        if pair not in held:                  # not even weighed: no parent holds half its values by format or meaning
            continue
        probability, _exact, value = held[pair]
        assert probability < key_head().threshold, (pair, probability)
        assert probability < ASK_FLOOR or value >= VALUE_FLOOR, (pair, held[pair])


def test_a_measure_inside_an_id_range_is_told_from_a_reference_by_its_header():
    """Six order lines whose units (1 to 3) all fall inside the customers' ids (1 to 4), and the same six with a
    customer id of the same values: by their values the two columns are one. The key head reads what the child's header
    says of itself (engine/relations.py KeyHead.reference, the feature child_reference): the reference is a key by
    the head alone, the measure is not, and the header reading stands lower for the measure. Before that reading the
    head fitted on the judged keys held BIRD's sales.quantity -> customers.customerid at 0.86 and cars' data.horsepower
    -> price.id at 0.95, and the regression suite's order_items.qty -> warehouse.wh_id at 0.98 (2026-12-03)."""
    from engine.relations import FEATURES, key_head, key_pairs, key_probabilities
    customers = {"name": "customers", "columns": ["id", "name"], "rows": [[1, "Holmes"], [2, "Clouseau"], [3, "Lupin"], [4, "Poirot"]]}
    lines = [[101, 1, 100], [102, 2, 310], [103, 3, 180], [104, 1, 20], [105, 2, 5], [106, 3, 7]]
    measure = {"name": "orders", "columns": ["order_id", "units", "amount"], "rows": lines}
    reference = {"name": "orders", "columns": ["order_id", "customer_id", "amount"], "rows": lines}
    threshold = key_head().threshold
    as_measure = key_probabilities([measure, customers])[("orders", "units", "customers", "id")][0]
    as_reference = key_probabilities([reference, customers])[("orders", "customer_id", "customers", "id")][0]
    assert as_reference >= threshold > as_measure, (as_reference, as_measure, threshold)
    read = {}
    for tables in ([measure, customers], [reference, customers]):
        pairs, matrix = key_pairs(tables)
        for (child, _parent), row in zip(pairs, matrix):
            read[child.name] = float(row[FEATURES.index("child_reference")])
    assert read["units"] < 0.3 < read["customer_id"], read


def test_tabs_with_the_same_columns_are_not_foreign_keys_of_each_other():
    # A customer's Keyword Stats workbook (2026-10-02): the Checklist and Inspection tabs are two exports of
    # one keyword-planner layout, and ingest linked Checklist."Avg. monthly searches" to the unique values of
    # Inspection."Avg. monthly searches", a measure, on the identical name alone. Tabs with the same columns are
    # siblings, never parent and child.
    columns = ["Keyword", "Avg. monthly searches", "Competition"]
    checklist = {"name": "Checklist", "columns": columns,
                 "rows": [["safety checklist", 5000, "Low"], ["forklift inspection checklist", 5000, "High"],
                          ["vehicle inspection checklist", 500, "Medium"], ["daily checklist", 500, "Low"]]}
    inspection = {"name": "Inspection", "columns": columns,
                  "rows": [["forklift inspection", 500, "Medium"], ["vehicle inspection", 5000, "Medium"],
                           ["home inspection", 50000, "High"]]}
    assert discover_fks([checklist, inspection]) == [], discover_fks([checklist, inspection])
    # Contrast: a same-named code column between differently shaped tables is still a reference.
    products = {"name": "products", "columns": ["sku", "title"], "rows": [["A1", "Pen"], ["B2", "Ink"], ["C3", "Pad"]]}
    sales = {"name": "sales", "columns": ["order", "sku", "qty"], "rows": [[1, "A1", 2], [2, "B2", 1], [3, "A1", 5]]}
    assert ("sales", "sku", "products", "sku") in discover_fks([products, sales]), discover_fks([products, sales])


def test_one_table_or_copies_of_one_export_profile_no_column_for_keys():
    """A request of one table, or of tabs of one layout, holds no candidate key, so key_pairs profiles none of its
    columns: profiling the 12,165-row childcare file's columns took 4.3 s of its first question on production
    (2026-12-01). Contrast: tables of two layouts are profiled and paired."""
    from engine import relations
    profiled = []
    real = relations._profile

    def counted(table, position):
        profiled.append((table["name"], position))
        return real(table, position)

    relations._profile = counted
    try:
        sites = {"name": "sites", "columns": ["Site", "County", "Meals"],
                 "rows": [["A", "Kings", 10], ["B", "Queens", 4], ["C", "Kings", 7]]}
        pairs, matrix = relations.key_pairs([sites])
        assert pairs == [] and matrix.shape == (0, len(relations.FEATURES)) and profiled == [], (pairs, profiled)
        copy = {"name": "sites 2025", "columns": ["meals", "site", "county"], "rows": [[3, "D", "Bronx"]]}
        assert relations.key_pairs([sites, copy])[0] == [] and profiled == [], profiled
        counties = {"name": "counties", "columns": ["County", "Region"], "rows": [["Kings", "NYC"], ["Queens", "NYC"]]}
        pairs, _matrix = relations.key_pairs([sites, counties])
        assert profiled and ("sites", "County", "counties", "County") in {
            (child.table, child.name, parent.table, parent.name) for child, parent in pairs}, pairs
    finally:
        relations._profile = real


def test_tabs_of_one_schema_hold_no_key_between_them():
    """Two tabs whose header names are one schema's (engine/sheet/families.py one_schema, the sheet compiler's family
    test: a later year's tab with a column added) are one export kept again, never parent and child: no key between
    them is taken, and the Decisions API is asked about none, however probable the head holds it. Fresh dev's nonpublic
    schools workbook, a tab a year with three columns added in 2010, took 2006's and 2008's site code as keys into
    2010's, and each tab was offered every figure a second time ("Site Code → Total Enrolled"); the enrollment
    workbook's tab by school was keyed to its tab by district, 31 of 32 columns the same (2026-12-04). The head still
    weighs such a candidate, as it was fitted. Contrast: each tab's county is still keyed to the table of counties."""
    from engine import relations
    columns = ["Site", "County", "Meals", "Snacks", "Suppers"]
    sites = {"name": "sites", "columns": columns,
             "rows": [[f"S{n:02d}", ("Kings", "Queens", "Bronx")[n % 3], 10 + n, n, 2 * n] for n in range(9)]}
    later = {"name": "sites 2025", "columns": [*columns, "Breakfasts"],
             "rows": [[f"S{n:02d}", ("Kings", "Queens", "Bronx")[n % 3], 20 + n, n, 3 * n, 5] for n in range(11)]}
    counties = {"name": "counties", "columns": ["County", "Region"],
                "rows": [["Kings", "NYC"], ["Queens", "NYC"], ["Bronx", "NYC"]]}
    tables = [sites, later, counties]
    asked = []
    real = relations.key_probabilities, relations.decide_keys

    def decide(_tables, asks):
        asked.append(dict(asks))
        return {}

    def found(held):
        relations.key_probabilities, relations.decide_keys = (lambda _tables: held), decide
        try:
            return {(fk["from_table"], fk["from_col"], fk["to_table"], fk["to_col"]) for fk in relations._discover_fks(tables, 0.9)}
        finally:
            relations.key_probabilities, relations.decide_keys = real

    county_keys = {("sites", "County", "counties", "County"), ("sites 2025", "County", "counties", "County")}
    held = {key: (0.97, 1.0, 1.0) for key in county_keys}
    assert found({**held, ("sites", "Site", "sites 2025", "Site"): (0.99, 1.0, 1.0)}) == county_keys
    # below the head's threshold it is a candidate the API would be asked about: it is not asked
    assert found({**held, ("sites", "Site", "sites 2025", "Site"): (0.5, 1.0, 1.0)}) == county_keys
    assert not any(asks for asks in asked), asked
    # contrast: the same probability between tables of two schemas is taken, or asked about
    assert ("sites", "Site", "counties", "County") in found({("sites", "Site", "counties", "County"): (0.99, 1.0, 1.0)})
    found({("sites", "Site", "counties", "County"): (0.5, 1.0, 1.0)})
    assert asked[-1] == {("sites", "Site"): [("counties", "County")]}, asked[-1]


def test_name_signaled_foreign_keys_still_resolve():
    # Contrastive: the name-signal requirement must NOT over-reject real FKs. An id-named FK (shops.city_id ->
    # cities.id) and the relationship-named STRING FK (orders.customer -> customers.name) both carry name evidence.
    cities = {"name": "cities", "columns": ["id", "city"], "rows": [[1, "Paris"], [2, "Lyon"], [3, "Nice"]]}
    shops = {"name": "shops", "columns": ["shop_id", "city_id", "rev"], "rows": [[9, 1, 5], [8, 2, 7], [7, 1, 3]]}
    assert ("shops", "city_id", "cities", "id") in discover_fks([cities, shops]), discover_fks([cities, shops])
    assert ("orders", "customer", "customers", "name") in discover_fks([CUSTOMERS, ORDERS_FK])


def test_foreign_key_names_keep_the_referenced_entity_namespace():
    from engine.relations import discover_fks as relationships
    students = {"name": "Students", "columns": ["student_id", "name"],
                "rows": [[1, "Ann"], [2, "Bo"], [3, "Cy"]]}
    enrolments = {"name": "Student_Enrolment", "columns": ["student_enrolment_id", "student_id", "term"],
                  "rows": [[1, 1, "A"], [2, 1, "B"], [3, 2, "A"]]}
    edges = relationships([students, enrolments])
    assert not any(edge["from_table"] == "Students" for edge in edges), edges
    assert not any(edge["from_col"] == "student_enrolment_id" for edge in edges), edges
    assert any(edge["from_col"] == "student_id" and edge["to_table"] == "Students" for edge in edges), edges
    # The same overlapping integers in another namespace establish no key by themselves: the head leaves the pair to the
    # Decisions API (test_values_inside_an_unrelated_key_are_no_key_by_inclusion_alone).
    from engine.relations import key_head, key_probabilities
    warehouses = {"name": "warehouses", "columns": ["id", "label"], "rows": [[1, "N"], [2, "S"], [3, "E"]]}
    events = {"name": "events", "columns": ["event_id", "unrelated_id"],
              "rows": [[10, 1], [11, 1], [12, 2]]}
    assert key_probabilities([warehouses, events])[("events", "unrelated_id", "warehouses", "id")][0] < key_head().threshold
    # Qualifying prefixes and camel case still name the final entity role.
    ships = {"name": "ships", "columns": ["id", "name"], "rows": [[1, "One"], [2, "Two"], [3, "Three"]]}
    for column in ("caused_by_ship_id", "homeShipId", "shipid"):
        events = {"name": "events", "columns": ["event_id", column], "rows": [[10, 1], [11, 1], [12, 2]]}
        edges = relationships([warehouses, ships, events])
        assert any(edge["from_col"] == column and edge["to_table"] == "ships" for edge in edges), edges
        assert not any(edge["from_table"] == "events" and edge["to_table"] == "warehouses" for edge in edges), edges


def test_a_declaration_naming_nothing_does_not_hide_the_named_parent_and_a_bridge_key_keeps_its_role():
    """Held-out 324 and holdout2 411, 2026-10-17. Spider musical declares actor.Musical_ID -> actor.Actor_ID; the
    declaration blocked the parent the key's own word names, musical.Musical_ID, and every actor-musical join was lost.
    A declared key blocks a discovered parent only where its name names its declared parent at least as well. And
    shop_membership's branch.Branch_ID was discovered as a reference to membership_register_branch.Member_ID because
    the bridge table's name ends in "branch": a referenced key naming another role (member) is no target for it."""
    from engine.relations import relate
    actors = {"name": "actor", "columns": ["Actor_ID", "Name", "Musical_ID"],
              "rows": [[1, "Ann", 1], [2, "Bo", 1], [3, "Cy", 2], [4, "Di", 3]]}
    musicals = {"name": "musical", "columns": ["Musical_ID", "Name"], "rows": [[1, "Cats"], [2, "Rent"], [3, "Hair"]]}
    declared = {"from_table": "actor", "from_col": "Musical_ID", "to_table": "actor", "to_col": "Actor_ID"}
    edges = relate([actors, musicals], explicit_fks=[declared])["fks"]
    assert any(edge["from_col"] == "Musical_ID" and edge["to_table"] == "musical" for edge in edges), edges
    branches = {"name": "branch", "columns": ["Branch_ID", "Name"], "rows": [[1, "North"], [2, "South"]]}
    members = {"name": "member", "columns": ["Member_ID", "Name"], "rows": [[1, "A"], [2, "B"], [3, "C"]]}
    bridge = {"name": "membership_register_branch", "columns": ["Member_ID", "Branch_ID"],
              "rows": [[1, 1], [2, 2], [3, 1]]}
    edges = relate([branches, members, bridge])["fks"]
    assert not any(edge["from_table"] == "branch" and edge["to_col"] == "Member_ID" for edge in edges), edges
    assert any(edge["from_table"] == "membership_register_branch" and edge["from_col"] == "Branch_ID"
               and edge["to_table"] == "branch" for edge in edges), edges


def test_a_keys_role_naming_another_table_is_no_reference_to_a_third():
    """Held-out 546, 2026-10-17: customers_and_invoices' Products.parent_product_id was discovered as a reference to
    Customers.customer_id, its integers falling inside the customer keys, and "the number of customers having an order
    on each product" joined products to customers by it. A key named for a role references an entity's own named key
    only where the role names no table: parent_product_id names a product. Contrast: stores.Manager_ID still refers to
    employees.Employee_ID, no table being named "manager"."""
    from engine.relations import relate
    customers = {"name": "Customers", "columns": ["customer_id", "customer_name"],
                 "rows": [[1, "Ann"], [2, "Bo"], [3, "Cy"], [4, "Di"]]}
    products = {"name": "Products", "columns": ["product_id", "parent_product_id", "product_name"],
                "rows": [[1, 4, "Cup"], [2, 4, "Mug"], [3, 1, "Pen"], [4, 1, "Ink"]]}
    edges = relate([customers, products])["fks"]
    assert not any(edge["from_col"] == "parent_product_id" and edge["to_table"] == "Customers" for edge in edges), edges
    employees = {"name": "employees", "columns": ["Employee_ID", "Name"], "rows": [[1, "Ann"], [2, "Bo"], [3, "Cy"]]}
    stores = {"name": "stores", "columns": ["Store_ID", "Manager_ID"], "rows": [[10, 1], [11, 1], [12, 2]]}
    edges = relate([employees, stores])["fks"]
    assert any(edge["from_col"] == "Manager_ID" and edge["to_table"] == "employees" for edge in edges), edges


def test_keys_compare_once_their_format_is_set_aside():
    """engine/relations.py format_key: a number by its value, a day by its date, a text by its letters and digits of
    any script without case. No word is read. Contrasts: two codes that differ in a digit, two words that differ."""
    from engine.relations import format_key
    assert format_key("1,001") == format_key(1001) == format_key("$1001.00") == format_key(Decimal("1001.0")) == "n1001"
    assert format_key("007") == format_key(7)
    assert format_key("2024-01-05") == format_key("1/5/2024") == "d2024-01-05"
    assert format_key("C-001 ") == format_key("c001") == format_key(" C 001")
    assert format_key("東京") == "t東京" and format_key("Müller") == format_key("MÜLLER")
    assert format_key("C-001") != format_key("C-002") and format_key("Lyon") != format_key("Lyons")
    assert format_key("") is None and format_key(None) is None and format_key("  ") is None
    # A cell that reads as a number with a million digits keys by its text: printing it exhausted memory (a BIRD
    # training database, 2026-11-30).
    assert format_key("1e999999") == "t1e999999" and format_key("1E-999999") == "t1e999999"


STATES = ["Alabama", "Alaska", "Arizona", "Arkansas", "Delaware", "Florida", "Georgia", "Hawaii", "Idaho", "Illinois"]
CONSUMERS = [190112, 27100, 325567, 103223, 44658, 4211902, 1305114, 22340, 101945, 398814]


def _state_tabs():
    """Two tabs of one workbook about the same states (fresh dev's CMS marketplace workbook, shrunk): each holds the
    state's total consumers, the same figure in both and unique in each."""
    enrollment = {"name": "2_by_enrollment_status", "columns": ["State Name", "Platform", "Number of Consumers", "New Consumers"],
                  "rows": [[state, "HC.gov", total, total // 7] for state, total in zip(STATES, CONSUMERS)]}
    premium = {"name": "5_by_premium", "columns": ["State Name", "Platform", "Number of Consumers", "Average Premium"],
               "rows": [[state, "HC.gov", total, 400 + i * 13] for i, (state, total) in enumerate(zip(STATES, CONSUMERS))]}
    return enrollment, premium


def test_keys_that_pair_the_same_rows_are_one_relation():
    """engine/relations.py _one_relation_per_pairing: two tables are related by which rows go with which. Tabs about the
    same states repeat each state's total, unique in each tab, and the totals were read as keys between the tabs beside the
    state, both ways (fresh dev FD-0021..0024, 2026-12-01: the Decisions API took them at 0.91 to 0.97). Each pairs the
    tabs' rows as the state does, so the most probable key stands for the relation and the totals are dropped. Contrast:
    a flight's origin and its destination pair a flight with two different airports, and both keys stand."""
    from engine.relations import _one_relation_per_pairing
    enrollment, premium = _state_tabs()
    tables = [enrollment, premium]
    order = {(t["name"], c): (i, j) for i, t in enumerate(tables) for j, c in enumerate(t["columns"])}
    best = {("5_by_premium", "State Name"): (1.0, "2_by_enrollment_status", "State Name", 1.0),
            ("5_by_premium", "Number of Consumers"): (0.96, "2_by_enrollment_status", "Number of Consumers", 1.0),
            ("2_by_enrollment_status", "Number of Consumers"): (0.97, "5_by_premium", "Number of Consumers", 1.0)}
    assert list(_one_relation_per_pairing(tables, best, order)) == [("5_by_premium", "State Name")]
    airports = {"name": "airports", "columns": ["code", "city"], "rows": [["JFK", "New York"], ["LAX", "Los Angeles"], ["ORD", "Chicago"]]}
    flights = {"name": "flights", "columns": ["flight", "origin", "destination"],
               "rows": [["AA1", "JFK", "LAX"], ["AA2", "LAX", "ORD"], ["AA3", "ORD", "JFK"], ["AA4", "JFK", "ORD"]]}
    tables = [airports, flights]
    order = {(t["name"], c): (i, j) for i, t in enumerate(tables) for j, c in enumerate(t["columns"])}
    best = {("flights", "origin"): (0.99, "airports", "code", 1.0), ("flights", "destination"): (0.98, "airports", "code", 1.0)}
    assert _one_relation_per_pairing(tables, best, order) == best


def test_a_figure_named_first_by_a_column_of_both_tabs_is_no_key():
    """engine/relations.py _side_by_side: the CMS workbook's tab by week held each state's total consumers, as its tab by
    premium did, and the Decisions API took the total for a key between them (fresh dev, 2026-12-05: 28 of the workbook's
    reads' 36 keys, all judged wrong or undecided) while each tab's State Name was keyed to the tab by enrollment status, so
    no key on the names stood between the two to drop the total beside (``_one_relation_per_pairing``). The total pairs the
    tabs' rows one to one, every row of both, and State Name, standing before it, pairs them the same: it is neither taken
    nor asked about. Contrasts: State Name itself, which nothing stands before, is still asked about; a table that extends
    another (savings.custid -> accounts.custid) holds no column of it; a key into a part of the other table's rows
    (department.mgr_ssn -> employee.ssn, its department beside it) pairs no side by side."""
    from engine import relations
    enrollment, premium = _state_tabs()
    week = {"name": "4_by_week", "columns": ["State Name", "Number of Consumers", "Week 1"],
            "rows": [[state, total, total // 9] for state, total in zip(STATES, CONSUMERS)]}
    tables = [enrollment, week, premium]
    asked = []
    real = relations.key_probabilities, relations.decide_keys

    def decide(_tables, asks):
        asked.append(dict(asks))
        return {}

    def ask(held):
        relations.key_probabilities, relations.decide_keys = (lambda _tables: held), decide
        try:
            relations._discover_fks(tables, 0.9)
        finally:
            relations.key_probabilities, relations.decide_keys = real
        return asked[-1]

    total = ("4_by_week", "Number of Consumers", "5_by_premium", "Number of Consumers")
    state = ("4_by_week", "State Name", "2_by_enrollment_status", "State Name")
    assert ask({total: (0.35, 1.0, 1.0), state: (0.06, 1.0, 1.0)}) == {("4_by_week", "State Name"): [("2_by_enrollment_status", "State Name")]}
    assert relations._side_by_side(tables, *total) and not relations._side_by_side(tables, *state)
    accounts = {"name": "accounts", "columns": ["custid", "name"], "rows": [[n, f"Customer {n}"] for n in range(1, 8)]}
    savings = {"name": "savings", "columns": ["balance", "custid"], "rows": [[100 * n + 7, n] for n in range(1, 8)]}
    assert not relations._side_by_side([accounts, savings], "savings", "custid", "accounts", "custid")
    employee = {"name": "employee", "columns": ["ssn", "dno"], "rows": [[100 + n, n] for n in range(1, 9)]}
    department = {"name": "department", "columns": ["dnumber", "mgr_ssn"], "rows": [[n, 100 + n] for n in (1, 4, 5)]}
    assert not relations._side_by_side([employee, department], "department", "mgr_ssn", "employee", "ssn")


def test_a_key_the_api_left_unanswered_is_asked_again_by_the_next_request():
    """engine/relations.py discover_fks: a Decisions call that fails leaves the children it asked about keyless, and the
    process kept that keyless result by the tables' content (``memoized``), so every later question on the workbook went
    without the key until the result aged out, while an instance whose call was answered joined it, unmarked (review of
    2026-12-06). A result derived while a call went unanswered stands for its own request alone: within it the keys
    stand as read, and the next request asks again and takes the key. An answered result is kept: a third request asks
    nothing."""
    import json

    import engine.llm as llm
    from engine import relations
    accounts = {"name": "accounts", "columns": ["custid", "name"], "rows": [[n, f"Holder {n}"] for n in range(11, 20)]}
    savings = {"name": "savings", "columns": ["balance", "custid"], "rows": [[100 * n + 3, n] for n in range(11, 20)]}
    tables = [accounts, savings]
    edge = ("savings", "custid", "accounts", "custid")
    calls = []

    def transport(payload):
        calls.append(payload)
        if len(calls) == 1:
            raise llm.LLMUnavailable("Decisions call failed (URLError)")
        questions = json.loads(payload.decode("utf-8"))["questions"]
        return {"answers": {name: {"probabilities": {option: float(option == "p1") for option in question["criteria"]}}
                            for name, question in questions.items()}, "tokens": 0}

    real = relations.key_probabilities, llm.DECISIONS_TRANSPORT
    relations.key_probabilities, llm.DECISIONS_TRANSPORT = (lambda _tables: {edge: (0.5, 1.0, 1.0)}), transport
    try:
        with relations.request_memo():
            assert relations.discover_fks(tables) == [] and relations.discover_fks(tables) == [] and len(calls) == 1
        for _request in range(2):
            with relations.request_memo():
                keys = [tuple(fk[k] for k in ("from_table", "from_col", "to_table", "to_col")) for fk in relations.discover_fks(tables)]
            assert keys == [edge], keys
        assert len(calls) == 2, "the answered result is kept: the third request asks nothing"
    finally:
        relations.key_probabilities, llm.DECISIONS_TRANSPORT = real


def test_a_figure_two_tabs_repeat_is_no_key_between_them():
    """The repeated totals of two tabs about the same states, through discover_fks: the state relates the tabs (a key
    between two columns of distinct values is listed both ways, and relate keeps one) and no total is a key (on
    59955ef6 the CMS workbook's tabs were keyed by their totals beside the state)."""
    from engine.relations import relate
    enrollment, premium = _state_tabs()
    edges = discover_fks([enrollment, premium])         # engine/joins.py: (child, column, parent, column)
    assert edges and all(edge[1] == edge[3] == "State Name" for edge in edges), edges
    assert [(e["from_col"], e["to_col"]) for e in relate([enrollment, premium])["fks"]] == [("State Name", "State Name")]


def test_a_keys_mapping_names_each_cells_parent_by_value_format_and_meaning():
    """engine/relations.py key_mapping: each distinct child cell's parent cell — the one equal to it as the join
    compares them, else the one of its format, else for text its nearest parent cell by meaning at the middle floor and
    the margin ahead of the next (engine/prepared.py WORD_ENCODER: here a four-dimensional stand-in for bge-m3). A cell no
    parent value is near enough maps to nothing."""
    import numpy as np

    import engine.prepared as prepared
    from engine.relations import key_mapping
    customers = {"name": "customers", "columns": ["name", "tier"],
                 "rows": [["Acme Corp", "Gold"], ["Globex", "Silver"], ["Initech", "Gold"], ["Umbrella", "Bronze"]]}
    orders = {"name": "orders", "columns": ["customer", "amount"],
              "rows": [["Acme Corp", 1], ["GLOBEX ", 2], ["Initech", 3], ["ACME Corporation", 4], ["Hooli", 5]]}
    axes = {"Acme Corp": [1, 0, 0, 0], "ACME Corporation": [0.97, 0.2, 0, 0], "Globex": [0, 1, 0, 0],
            "Initech": [0, 0, 1, 0], "Umbrella": [0, 0, 0, 1], "Hooli": [0.5, 0.5, 0.5, 0.5]}

    def vectors(texts):
        rows = np.array([axes[text] for text in texts], dtype=np.float32)
        return rows / np.linalg.norm(rows, axis=1, keepdims=True)
    edge = {"from_table": "orders", "from_col": "customer", "to_table": "customers", "to_col": "name"}
    held, prepared.WORD_ENCODER = prepared.WORD_ENCODER, vectors
    try:
        mapping = dict(key_mapping([customers, orders], edge))
    finally:
        prepared.WORD_ENCODER = held
    assert mapping == {"Acme Corp": "Acme Corp", "GLOBEX": "Globex", "Initech": "Initech", "ACME Corporation": "Acme Corp"}, mapping
    numbers = {"name": "items", "columns": ["product", "qty"], "rows": [["1,001", 1], ["1002", 2], ["77", 3]]}
    products = {"name": "products", "columns": ["product", "title"], "rows": [[1001, "Pen"], [1002, "Ink"], [1003, "Pad"]]}
    edge = {"from_table": "items", "from_col": "product", "to_table": "products", "to_col": "product"}
    assert dict(key_mapping([products, numbers], edge)) == {"1,001": "1001", "1002": "1002"}


def test_explicit_relationship_prevents_a_competing_inferred_parent():
    from engine.relations import relate
    left = {"name": "archived_codes", "columns": ["id", "label"], "rows": [[1, "A"], [2, "B"], [3, "C"]]}
    right = {"name": "codes", "columns": ["id", "description"], "rows": [[1, "D"], [2, "E"], [3, "F"]]}
    records = {"name": "records", "columns": ["id", "code_id"], "rows": [[10, 1], [11, 1], [12, 2]]}
    declared = {"from_table": "records", "from_col": "code_id", "to_table": "archived_codes", "to_col": "id"}
    result = relate([left, right, records], explicit_fks=[declared])
    edges = [edge for edge in result["fks"] if edge["from_table"] == "records" and edge["from_col"] == "code_id"]
    assert len(edges) == 1 and edges[0]["to_table"] == "archived_codes" and edges[0]["explicit"], edges
    # An unrelated source column may still discover its own relationship.
    carriers = {"name": "carriers", "columns": ["id", "name"], "rows": [[1, "Alpha"], [2, "Beta"]]}
    records = dict(records, columns=["id", "code_id", "carrier"], rows=[[10, 1, 1], [11, 1, 1], [12, 2, 2]])
    result = relate([left, right, carriers, records], explicit_fks=[declared])
    assert any(edge["from_col"] == "carrier" and edge["to_table"] == "carriers" for edge in result["fks"]), result
    # A current 1:1 extent does not require a reverse discovery to re-label the
    # parent's own identity as a reference back into its declared child.
    pets = {"name": "Pets", "columns": ["PetID", "name"], "rows": [[1, "A"], [2, "B"]]}
    owned = {"name": "Has_Pet", "columns": ["StudentID", "PetID"], "rows": [[10, 1], [11, 2]]}
    result = relate([pets, owned], explicit_fks=[
        {"from_table": "Has_Pet", "from_col": "PetID", "to_table": "Pets", "to_col": "PetID"}])
    assert len(result["fks"]) == 1 and result["fks"][0]["explicit"], result



def _agg_result(rows, functions=("SUM",), columns=("sum",)):
    """The serve() payload shape as it exists BEFORE provenance decoration: the typed planner has
    published aggregate evidence in `computation`, but `column_provenance` is not attached yet."""
    return {"question": "q", "sql": "SELECT SUM(...)", "result": {"columns": list(columns), "rows": rows},
            "computation": {"verified": True, "source": "typed_ast", "branches": [
                {"outputs": [{"numeric": True, "aggregate_functions": list(functions)}]}]}}


def test_aggregate_over_zero_rows_is_not_presented_as_an_answer():
    """Regression for an OBSERVED silent wrong answer (2026-09-08). SUM over an empty relation is one
    all-NULL row, which rendered as [['']] and was returned with no clarify -- 'total budget in
    Africa' on a dataset with no African row looked exactly like a real answer. That blank is what
    made a mis-routed world join fail silently instead of visibly."""
    out = verify_nonempty(_agg_result([[""]]), "total budget in Africa")
    assert out.get("clarify") is True, f"an empty aggregate must not be an answer, got {out}"
    assert out.get("result") is None, f"the blank result must not survive, got {out}"
    # The reason is the reply a user reads: the aggregate in their words, not "SUM".
    assert "no total" in (out.get("reason") or ""), f"the reason must name the aggregate, got {out}"
    assert "SUM" not in out["reason"], f"the reason must be written for a reader, got {out}"


def test_real_aggregates_and_plain_selects_are_untouched():
    """The gate must be narrow: only an ALL-empty single row whose every output is typed as an
    aggregate. A real total, a genuine zero COUNT, a plain SELECT, and a multi-row result all pass."""
    unchanged = {
        "a real total": (_agg_result([[113000]]), "total budget"),
        "a genuine zero count": (_agg_result([[0]], functions=("COUNT",), columns=("count",)),
                                 "how many leads in Africa"),
        "a multi-row aggregate": (_agg_result([[1], [2]]), "budget by country"),
        # No aggregate evidence -> never second-guessed, even though the single cell is empty.
        "a plain select of an empty cell": ({"question": "q", "result": {"columns": ["remark"], "rows": [[""]]},
                                             "computation": {"branches": [{"outputs": [{"aggregate_functions": []}]}]}},
                                            "the remark for Bo"),
        "a payload with no computation": ({"question": "q", "result": {"columns": ["x"], "rows": [[""]]}}, "x"),
    }
    for label, (payload, question) in unchanged.items():
        out = verify_nonempty(payload, question)
        assert out is payload, f"{label} must pass through the gate untouched, got {out}"


def test_words_that_name_the_sheet_leave_nothing_to_search_for():
    """Production, 2026-09-27: 'amount in france' left the word 'amount' after France was resolved, and
    that column name became a free-text search. The semantic path ranked France's orders by similarity to
    the word, capped them at ten, and showed one opaque step instead of the lookup and the filter. A search
    needs a word about the rows' content; the sheet's own vocabulary is not one."""
    sales = [{"table": "sales", "name": name} for name in
             ("order ID", "customer", "city", "tier", "ordered", "currency", "amount")]
    for question in ("amount in france", "customers in France", "orders in france", "sales in france",
                     "rows in france", "amounts and cities in France"):
        assert semantic_predicate(question, ["France"], sales) == "", question
    # Same sheet, words about the rows' content: the search keeps the question's words, including the
    # ones that also name a column, so the embedding sees the whole phrase.
    assert semantic_predicate("trench coat orders in france", ["France"], sales) == "trench coat orders"
    remarks = [{"table": "orders", "name": "remarks"}, {"table": "orders", "name": "city"}]
    assert semantic_predicate("who complained about bad delivery in France", ["France"], remarks) == "bad delivery"
    # Without a schema, nothing is sheet vocabulary.
    assert semantic_predicate("amount in france", ["France"]) == "amount"


def test_grammar_computations_and_exclusions_are_not_searched_for():
    """'everything in France' searched the free text for the word 'everything' (2026-09-27). A search needs
    a content word: closed-class words (the caller passes spaCy's reading, engine.closed_class) carry
    grammar. A question that asks for a computation ('highest') or an exclusion ('without') is never a
    search: similarity and word matching cannot express either."""
    sales = [{"table": "sales", "name": name} for name in
             ("order ID", "customer", "city", "tier", "ordered", "currency", "amount")]
    trench = "who ordered a trench coat in france"
    assert semantic_predicate(trench, ["France"], sales, closed={"who", "a", "in"}) == "ordered trench coat"
    assert content_words(trench, ["France"], sales, closed={"who", "a", "in"}) == ["trench", "coat"]
    assert semantic_predicate("trench coat orders in France", ["France"], sales, closed={"in"}) == "trench coat orders"
    for question, closed in (("everything in france", {"everything", "in"}),
                             ("anything from france", {"anything", "from"}),
                             ("What is the highest amount paid?", {"what", "is", "the", "?"}),
                             ("orders in France without a trench coat", {"in", "a"})):
        assert semantic_predicate(question, ["France"], sales, closed=closed) == "", question
    # A quoted cell value is an exact filter, dropped like the country ('Gold' is a tier): nothing is left to
    # search for. With a phrase beside it, the search keeps only the phrase.
    assert semantic_predicate("gold customers in france", ["France", "Gold"], sales, closed={"in"}) == ""
    assert content_words("who ordered a trench coat in paris", ["Paris"], sales,
                         closed={"who", "a", "in"}) == ["trench", "coat"]
    # An adverb that asks for the total is realized by the operator, not a constraint the query dropped: 'the
    # total population of these cities combined' was declined for 'combined' (2026-09-28). Contrast: a real
    # content word beside it still counts.
    cities = [{"table": "jp", "name": name} for name in ("city", "units")]
    for question, expected in (("What is the total population of these cities combined?", ["population"]),
                               ("units sold altogether", ["sold"]), ("the overall average units", [])):
        assert content_words(question, [], cities, closed={"what", "is", "the", "of", "these", "?"}) \
            == expected, question
    assert content_words("units sold in gold cities combined", [], cities, closed={"in"}) == ["sold", "gold"]


def test_a_comparison_binds_the_attribute_it_names():
    # 'What is the total sales in big cities with population over 1,000,000?' was served as an empty table of
    # cities: the comparison thresholded the sales total whatever it named, and the mentioned cities became a
    # grouping (2026-09-28). Population is a row attribute, so it keeps rows before the one total.
    for question, cmp, value, total in (
        ("What is the total sales in big cities with population over 1,000,000?", ">", 1000000, 350),
        ("What is the total sales in cities with population under 1,000,000?", "<", 1000000, 70),
        ("total sales in cities with a population of over 2.5 million", ">", 2500000, 300),
        ("total sales in cities with more than 1 million population", ">", 1000000, 350),
        ("What is the total sales in cities whose population is at least 2,751,862?", ">=", 2751862, 300),
    ):
        run = _run(question, world=CITY_WORLD, tables=(CITY_SALES,))
        assert _steps(run) == [("filter", [("population", cmp, Decimal(value))]), ("group_agg", [])], \
            (question, _steps(run))
        assert run["answer"]["rows"] == [[total]], (question, run["answer"])


def test_a_comparison_on_the_measure_still_thresholds_each_total():
    # Contrast: 'cities with total sales over 100' compares the aggregated measure, so it stays a threshold on
    # each city's total. A comparison that names no column ('cities that sold over 100') thresholds the metric
    # as before.
    for question in ("cities with total sales over 100", "which cities sold over 100"):
        run = _run(question, world=CITY_WORLD, tables=(CITY_SALES,))
        assert _steps(run) == [("group_agg", ["city"]), ("having", [("sales", ">", Decimal(100))])], \
            (question, _steps(run))
    # 'total amount' is what is compared, so another numeric column never takes over as the measure.
    orders = {"name": "orders", "columns": ["customer", "quantity", "amount"],
              "rows": [["Ada", 1, 120], ["Bob", 5, 80], ["Ada", 2, 150], ["Eve", 9, 40]]}
    run = _run("customers with total amount over 100", world=None, tables=(orders,))
    assert _steps(run) == [("group_agg", ["customer"]), ("having", [("amount", ">", Decimal(100))])], _steps(run)
    assert run["bindings"]["steps"][0]["aggs"] == [("SUM", "amount", "amount")], run["bindings"]["steps"]


def test_the_restricted_noun_groups_only_when_the_question_asks_for_it():
    # Negative: the cities a row threshold restricts are one set to total, unless the question groups them
    # ('by city') or asks for no aggregate at all ('which cities ...'), which lists them.
    run = _run("total sales by city for cities with population over 1,000,000",
               world=CITY_WORLD, tables=(CITY_SALES,))
    assert _steps(run) == [("filter", [("population", ">", Decimal(1000000))]), ("group_agg", ["city"])], _steps(run)
    assert sorted(map(tuple, run["answer"]["rows"])) == [("Nagoya", 50), ("Osaka", 200), ("Tokyo", 100)]
    run = _run("Which cities have a population greater than 1,000,000?", world=CITY_WORLD, tables=(CITY_ORDERS,))
    assert _steps(run)[0] == ("filter", [("population", ">", Decimal(1000000))]), _steps(run)
    assert sorted(row[0] for row in run["answer"]["rows"]) == ["Nagoya", "Osaka", "Tokyo"], run["answer"]
    run = _run("How many cities have a population over 1,000,000?", world=CITY_WORLD, tables=(CITY_SALES,))
    assert run["answer"]["rows"] == [[3]], run["answer"]


def test_a_noun_an_aggregate_runs_over_is_not_a_grouping():
    # 'What is the average population of these cities?' and 'What is the total population of these cities
    # combined?' were served as per-city tables: every text column a question mentioned became a grouping
    # (2026-09-28). A noun named only as the set an aggregate runs over is one set.
    for question, function in (("What is the average population of these cities?", "AVG"),
                               ("What is the total population of these cities combined?", "SUM"),
                               ("total population for the cities", "SUM")):
        run = _run(question, world=CITY_WORLD, tables=(CITY_SALES,))
        steps = [(step["op"], step["by"], step["aggs"]) for step in run["bindings"]["steps"]]
        assert steps == [("group_agg", [], [(function, "population", "population")])], (question, steps)
    run = _run("What is the total population of these cities combined?", world=CITY_WORLD, tables=(CITY_SALES,))
    assert run["answer"]["rows"] == [[20748671]], run["answer"]
    # Contrast: a grouping cue keeps the grouping, including 'each of the cities' and a second column's 'by'.
    for question, by in (("total population by country", ["country"]),
                         ("What is the population of each city?", ["city"]),
                         ("total sales for each of the cities", ["city"]),
                         ("average population of these cities by country", ["country"])):
        run = _run(question, world=CITY_WORLD, tables=(CITY_SALES,))
        assert run["bindings"]["steps"][0]["by"] == by, (question, run["bindings"]["steps"])
    # Negative: a ranked noun is what the answer lists, whether ranked by a number or by a ranking word.
    for question in ("Which are the top 2 cities by population?", "total population of the top 3 cities"):
        run = _run(question, world=CITY_WORLD, tables=(CITY_SALES,))
        assert [(step["op"], step.get("by")) for step in run["bindings"]["steps"]][:1] == [("group_agg", ["city"])] \
            and run["bindings"]["steps"][-1]["op"] == "topn", (question, run["bindings"]["steps"])


def test_the_table_name_is_not_a_grouping_column():
    """'total amount of GBP orders in Europe' on the customer-orders sheet listed five items instead of one
    total (2026-09-30): 'orders' names the rows being summed, but the loose stem match read it as the
    `ordered` column ('ordered'[:5] == 'order') and grouped by it."""
    import csv
    from pathlib import Path

    rows = list(csv.reader((Path(__file__).resolve().parents[1] / "web" / "public" / "dataset" / "customer-orders"
                            / "orders.csv").read_text(encoding="utf-8").splitlines()))
    table = {"name": "orders", "columns": rows[0], "rows": rows[1:]}
    engine = ComposeEngine()
    for question, by in (("total amount of GBP orders", []),          # the table's rows: one total
                         ("total amount of orders", []),
                         ("total amount by ordered", ["ordered"]),    # contrast: the column named outright
                         ("total amount of orders by tier", ["tier"]),
                         ("total amount by customer", ["customer"])):  # negative: another column is untouched
        steps = engine.plan(question, table)
        assert [step.get("by") for step in steps if step.get("op") == "group_agg"] == [by], (question, steps)
    # Served through the view stack, the plan reads a materialized view ('filter_1'), not the sheet: the uploaded
    # sheet's name must still be claimed there. The GBP value filter keeps the five London rows: 810.
    run = _run("total amount of GBP orders", world=None, tables=(table,))
    assert run["answer"]["rows"] == [[810]], run["answer"]


def test_a_learned_ranking_needs_a_ranking_word():
    """The learned head fired TOPN (and GROUP) on 'total amount in North America in USD' and compose served
    the top 3 customers (2026-09-30). A ranking changes which rows answer, so it needs the question to rank."""
    import csv
    from pathlib import Path

    rows = list(csv.reader((Path(__file__).resolve().parents[1] / "web" / "public" / "dataset" / "customer-orders"
                            / "orders.csv").read_text(encoding="utf-8").splitlines()))
    table = {"name": "orders", "columns": rows[0], "rows": rows[1:]}
    engine = ComposeEngine(reader=None)
    head = frozenset({"TOPN", "GROUP"})
    steps = engine.plan("total amount in North America", table, prims=head)
    assert [(step["op"], step.get("by")) for step in steps] == [("group_agg", [])], steps
    steps = engine.plan("total amount sorted by", table, prims=frozenset({"SORT"}))   # an explicit sort cue
    assert any(step["op"] == "sort" for step in steps), steps
    # Contrast: a ranking word keeps the head's ranking, with its entity.
    for question in ("top customers by total amount", "which customer spent the most"):
        steps = engine.plan(question, table, prims=head)
        assert steps[-1]["op"] == "topn" and steps[0].get("by") == ["customer"], (question, steps)


class Skipped(Exception):
    """A test that cannot run here, said so in the summary: never counted as passed."""


def _needs_the_reader() -> None:
    """The own-data path reads a workbook with the stock reader, which needs torch; public CI installs none."""
    import importlib.util

    try:
        missing = importlib.util.find_spec("torch") is None
    except ValueError:      # a test that stands torch in as None
        missing = True
    if missing:
        raise Skipped("needs torch (the stock reader); the engine image installs it")


def test_a_question_the_reader_decides_skips_the_world_lookup():
    """An eight-tab workbook (2026-10-05): an own-data question that tripped the compose gate (a grouping, a
    top-N) first looked the upload up in the world, typing every text column of every tab, for 32 s; compose
    then could not own the plan. A question the Decisions path decides goes straight to the delegate
    (engine.decomposition.search_probe's selection, engine.routing.reader_decides), whatever its reading reads: the
    upload's own columns or a column the request's links reach (a city's continent, a city's population; until
    2026-12-09 such a reading built the compose plan, world lookup included). One the path holds very likely wrong
    still does. Since 2026-11-28 the delegate is told the reader decided, so its own world routes (the knowledgebase
    join, the non-geo lookup, the search) are not consulted either. Since 2026-12-08 no word of the question decides
    it: until then a question that named a world type ("which country") or measure ("population") the upload's
    columns lacked skipped the reader."""
    _needs_the_reader()
    from types import SimpleNamespace
    from unittest.mock import Mock

    from engine.deterministic.context import analysis_execution_context
    from engine.knowledge_compose import ComposedKnowledgeQuery
    from engine.program.language import Agg, Col
    from engine.program.names import SUM
    from engine.sheet.names import V_NUMBER, V_TEXT
    from engine.sql_ast import Literal, SelectItem, SelectQuery
    from engine.sql_candidate import ScoredQuery
    from engine.sql_rank import PoolSelection
    from tests.test_sql_ast import _hermetic_planner

    orders = {"name": "orders", "columns": ["city", "plan", "amount"],
              "rows": [["Paris", "basic", 10], ["Lyon", "pro", 20], ["Paris", "pro", 5]]}
    served = {"question": "q", "result": {"columns": ["plan", "total"], "rows": [["basic", 10], ["pro", 25]]}}
    reading = ScoredQuery(SelectQuery((SelectItem(Literal(1)),), "_one"), "SELECT 1", 0.9, ("the total of amount for each plan",))

    def host_of(decided, reaches=None):
        # ``reaches``: the kind of the column the links reach that the reading takes (None: the upload's own columns);
        # an undecided reading is the one the path holds very likely wrong
        planner = _hermetic_planner()
        program = Agg(SUM, Col("t0", 2), "t0")
        catalog = None if reaches is None else SimpleNamespace(reached=lambda column: column == Col("t0", 2),
                                                               column_kind=lambda column: reaches)
        planner.select_query = lambda question, tables: PoolSelection(
            (reading,), (0,), 0 if decided else None, 0.9 if decided else 0.2, None if decided else 0,
            programs=(program,), catalog=catalog)
        planner.serve = Mock(return_value=served)
        host = ComposedKnowledgeQuery.__new__(ComposedKnowledgeQuery)
        host.qw = planner
        host._composed = Mock(return_value=True)
        host._world_lookup = Mock(return_value=None)
        host._emit_response_views = Mock()
        host.reason = Mock()
        host.reason.run.return_value = {"views": [], "world_dependency": None, "plan": [], "primitives": [],
                                        "bindings": {}, "answer": {"columns": [], "rows": []}}
        return host

    from engine.prepared import scratch_database

    sub = "c_" + "5" * 32
    host = host_of(True)
    with analysis_execution_context({"slug": "totals", "revision": 1}, sub), scratch_database() as database:
        # the world layer registered the request's links (engine/knowledge.py _serve): the reader saw what the
        # upload reaches, so its reading of the upload's own columns says the question needs none of it
        database.link_with(lambda tables: None, world=True)
        assert host.serve([orders], "total amount by plan", sub) is served
        host._world_lookup.assert_not_called()
        host.reason.run.assert_not_called()
        host._composed.assert_not_called()
        assert host.qw.serve.call_args.kwargs["reader_only"] is True, "the delegate's world routes are not consulted"
        # A decided reading that takes a column the links reach (a city's continent, a city's population) is the
        # answer too: until 2026-12-09 it built the compose plan, world lookup included, and the world routes answered.
        for kind, asked in ((V_TEXT, "total amount by continent"), (V_NUMBER, "total population of the cities")):
            reaching = host_of(True, reaches=kind)
            assert reaching.serve([orders], asked, sub) is served
            assert reaching.qw.serve.call_args.kwargs["reader_only"] is True
            reaching._world_lookup.assert_not_called()
            reaching._composed.assert_not_called()
            reaching.reason.run.assert_not_called()
        # Contrast: a reading the path holds very likely wrong that takes a number the links reach is a world measure:
        # evidence for the compose plan, world lookup included; a world text column is none.
        measuring = host_of(False, reaches=V_NUMBER)
        measuring.serve([orders], "total population of the cities", sub)
        assert measuring._composed.call_args.args[2] is True
        measuring._world_lookup.assert_called_once()
        assert "reader_only" not in measuring.qw.serve.call_args.kwargs
        texting = host_of(False, reaches=V_TEXT)
        texting.serve([orders], "total amount by continent", sub)
        assert texting._composed.call_args.args[2] is False, "a world text column is no world measure"
        texting._world_lookup.assert_called_once()
        # ... and a world word in the question decides nothing: "which country" over a sheet with no country column,
        # read from the upload's own columns, is the upload's answer (until 2026-12-08 it was not put to the reader).
        asking = host_of(True)
        asking.serve([orders], "which country has the highest total amount", sub)
        assert asking.qw.serve.call_args.kwargs["reader_only"] is True
        asking._world_lookup.assert_not_called()
        # ... nor does one that keeps a question from compose: until 2026-12-08 "unique" beside a count word and an
        # uploaded column's name did (the production failure of 2026-09-14 grouped distinct order IDs by country).
        # Read from the upload's own columns, the question is the upload's answer before the compose gate is asked.
        customers = {"name": "customers", "columns": ["order ID", "customer", "city"],
                     "rows": [[101, "Holmes", "Paris"], [102, "Watson", "Lyon"], [101, "Holmes", "Paris"]]}
        counting = host_of(True)
        counting.serve([customers], "Count the unique values in the 'order ID' column across all data rows.", sub)
        assert counting.qw.serve.call_args.kwargs["reader_only"] is True
        counting._composed.assert_not_called()
        counting._world_lookup.assert_not_called()
        # Contrast: a question that states the currency it wants needs the world's rates whatever the upload holds:
        # the reader is not asked before the routes that convert (it is still asked before a compose plan is built).
        converting = host_of(True)
        converting._composed = Mock(return_value=False)
        asked = []
        held = converting.qw.select_query
        converting.qw.select_query = lambda question, tables: asked.append(question) or held(question, tables)
        converting.serve([orders], "total amount by plan in US dollars", sub)
        assert not asked and "reader_only" not in converting.qw.serve.call_args.kwargs
    with analysis_execution_context({"slug": "totals", "revision": 1}, sub):
        # Contrast: a request whose links no world layer registered (a caller of this host alone). Its reader was
        # shown nothing of the world: the question still skips compose, and the delegate's world routes still decide.
        unlinked = host_of(True)
        assert unlinked.serve([orders], "total amount by plan", sub) is served
        unlinked._world_lookup.assert_not_called()
        assert "reader_only" not in unlinked.qw.serve.call_args.kwargs
        # Contrast: a question the path holds very likely wrong is not decided.
        unsure = host_of(False)
        unsure.serve([orders], "total amount by plan", sub)
        unsure._world_lookup.assert_called_once()


def test_a_decided_question_reads_no_world_routes_operator():
    """A question the reader decided reaches the world layer with ``reader_only``: no world route is consulted, so the
    unified encoder's reading of its operator (``read_op_all``), which only the world routes use, is not read either.
    It was read on every own-data turn, about 0.5 s of each warm turn on an instance (the 29b597f5 gate's warm turns,
    2026-12-12: ``encode_ms`` 440-570 of an engine call of 0.8-4 s). A question that names a currency to answer in still
    reads it on the upload's layer (a knowledgebase rate may bind its total); without ``reader_only`` both layers read
    it as before."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from engine.entities import EntityQuery
    from engine.knowledge_query import KnowledgeQuery
    from engine.knowledge_tables import KnowledgeTableQuery

    upload = {"question": "q", "result": {"columns": ["total"], "rows": [[30]]}, "sql": "SELECT 30"}
    read = []

    def operator(question, schema):
        read.append(question)
        return ("SUM", "orders", "amount")

    def unread(*args):
        raise AssertionError("the world routes' reading was read for a decided question")

    # the hybrid search's layer (engine/knowledge_query.py KnowledgeQuery.serve)
    def search_layer(reading):
        return SimpleNamespace(ingest=lambda tables, explicit_fks=(): ([], []), schema=lambda *args: ([], {}, {}),
                               _measure_refusal=lambda *args: None, read_op_all=reading, _resolve=unread,
                               _own_value_matches=unread)

    with patch.object(EntityQuery, "serve", lambda self, *args, **kwargs: {"error": "delegated", "result": None}):
        assert KnowledgeQuery.serve(search_layer(unread), [], "total amount", reader_only=True)["error"] == "delegated"
        assert KnowledgeQuery.serve(search_layer(operator), [], "total amount")["error"] == "delegated"
    assert read == ["total amount"], "without reader_only the search's layer still reads the operator"

    # the upload's layer (engine/knowledge_tables.py KnowledgeTableQuery.serve)
    read.clear()

    def table_layer(reading):
        layer = SimpleNamespace(
            q11=SimpleNamespace(ingest=lambda tables: ([], []), schema=lambda *args: ([], {}, {}),
                                serve=lambda *args: upload),
            route=lambda table: {}, column_dims=lambda *args: {}, read_op_all=reading,
            _currency_conversion_binding=lambda *args: None, _world_rate_binding=lambda *args: None,
            meaning_filter=unread, _own_value_matches=unread, world_target=unread, _debug_input=lambda *args: {})
        layer._serve_upload = lambda *args: KnowledgeTableQuery._serve_upload(layer, *args)
        return layer

    decided = KnowledgeTableQuery.serve(table_layer(unread), [], "total amount", as_of="2026-12-12", reader_only=True)
    assert decided["result"] is upload["result"]
    converting = KnowledgeTableQuery.serve(table_layer(operator), [], "total amount in USD", as_of="2026-12-12",
                                           reader_only=True)
    assert converting["result"] is upload["result"]
    assert read == ["total amount in USD"], "a currency to answer in is read for its knowledgebase rate"


def test_a_world_routes_failure_never_takes_the_place_of_the_uploads_answer():
    """Owner, 2026-11-21: "never ask back unless the question is wrong. You can't push your failure to users". A world
    route that errors ("no foreign key relates sheet ..."), or asks back about what it could not do itself (names its
    lookup could not match, a word its query left out), served that in place of the answer the own-data path had: 6
    of fresh dev's first 60 questions as served and 3 of the frozen 212 (2026-11-28). The upload's answer is served
    instead, with its mark. A question back that says the question or the sheet is wrong stands (the measure it
    names is no number: a total never skips a text cell), and so does the failure when the upload has no answer."""
    from unittest.mock import Mock

    from engine.knowledge import KnowledgeReasoner
    from engine.query_contract import DROPPED_PART_MODEL, UNMATCHED_NAMES_MODEL, UNREADABLE_MEASURE_MODEL
    from engine.tables import NO_CANDIDATE, PROGRAM_MODEL

    orders = {"name": "orders", "columns": ["state", "amount"], "rows": [["Ohio", 10], ["Utah", 20]]}
    own = {"question": "q", "result": {"columns": ["total"], "rows": [[30]]}, "model": PROGRAM_MODEL,
           "check": {"state": "warned", "level": "likely_wrong", "confidence": 0.5, "reason": "r"}}

    def served(response, uploads_answer=own, **more):
        reasoner = KnowledgeReasoner.__new__(KnowledgeReasoner)
        reasoner.qw = Mock()
        reasoner.qw.serve.return_value = uploads_answer
        kept = reasoner._upload_stands(response, more.pop("tables", [orders]), "total amount by state", "c_" + "7" * 32, None,
                                       more.pop("explicit_fks", ()), (), more.pop("decomposition", None))
        return kept, reasoner.qw.serve

    join = "engine - CSV -> knowledgebase join + bitemporal/freshness"
    failures = ({"error": "no foreign key relates sheet 'a' to 'b' — cannot combine them", "result": None, "model": join},
                {"error": "KeyError: 'x'", "result": None},
                {"clarify": True, "reason": "3 of the 3 State names in your sheet could not be matched", "result": None, "model": UNMATCHED_NAMES_MODEL},
                {"clarify": True, "dropped": ["state"], "model": DROPPED_PART_MODEL},
                {"result": {"columns": ["name"], "rows": []}, "error": None, "model": "engine - unified encoder: world bridge + semantic rank"})
    for response in failures:
        kept, delegate = served(response)
        assert kept is own, response
        assert delegate.call_args.kwargs["reader_only"] is True, "the upload's own answer: no world route is asked again"
    # the upload's marked answer with no rows is still its answer (owed the retry); its own word that nothing matches too
    listed_nothing = {"error": NO_CANDIDATE, "result": None, "model": PROGRAM_MODEL,
                      "check": {"state": "erred", "level": "very_likely_wrong", "confidence": None, "reason": "r"}}
    assert served(failures[0], listed_nothing)[0] is listed_nothing
    # stands: a question back that says the question is wrong, a request for its parts, the own-data path's own reply,
    # an answer, a request with declared keys or a decomposition, and a failure the upload cannot better
    no_rows = {"clarify": True, "reason": "No rows in your data match this question", "model": "engine - clarify (the query matched no rows)"}
    parts = {"clarify": True, "decomposition_required": {"reason": "long"}, "model": "engine - typed AST decomposition requested"}
    answer = {"result": {"columns": ["x"], "rows": [[1]]}, "model": join}
    unreadable = {"clarify": True, "reason": "amount holds text", "result": None, "model": UNREADABLE_MEASURE_MODEL}
    for response in (no_rows, parts, listed_nothing, answer, unreadable):
        kept, delegate = served(response)
        assert kept is response and not delegate.called, response
    assert served(failures[0], explicit_fks=(("a", "b"),))[0] is failures[0]
    assert served(failures[0], decomposition={"nodes": []})[0] is failures[0]
    assert served(failures[0], tables=[])[0] is failures[0]
    nothing = {"error": "boom", "result": None}
    assert served(failures[0], nothing)[0] is failures[0], "the upload has no answer either: the failure is what there is"


def test_a_sheets_title_is_no_column_for_the_unreadable_measure_refusal():
    """The refusal of a total over a column holding a cell that is no number names a column of the request's first
    line. On a sheet whose first line is its title, that "column" is the title and the cells under it are the
    sheet's labels: "which state had the highest monthly average number of total TANF recipient families" was
    refused naming the 59 states under "TANF: Total Number of Families" (fresh dev as served, 2026-11-28). The
    refusal stands only where the sheet compiler names a column so; a real column of text amounts is still one."""
    _needs_the_reader()
    from engine.knowledge_query import KnowledgeQuery
    from engine.tables import normalize_tables

    titled = normalize_tables([{"name": "TFam", "columns": ["TANF: Total Number of Families", "", "", ""], "rows": [
        ["Fiscal Year 2023", "", "", ""], ["State", "Oct-22", "Nov-22", "Average FY 2023"], ["U.S. Totals", 300, 320, 310],
        ["Alabama", 100, 110, 105], ["Alaska", 90, 95, 92.5], ["Arizona", 110, 115, 112.5]]}])
    assert not KnowledgeQuery._compiled_column(titled, "TANF: Total Number of Families")
    assert KnowledgeQuery._compiled_column(titled, "State") and KnowledgeQuery._compiled_column(titled, "average fy 2023")
    plain = normalize_tables([{"name": "orders", "columns": ["city", "amount"], "rows": [["Paris", "12 EUR"], ["Lyon", 5], ["Nice", 7]]}])
    assert KnowledgeQuery._compiled_column(plain, "amount"), "a text amount under its own header is still refused by name"


def test_a_decided_total_over_withheld_cells_is_answered_not_refused():
    """The never-read set's read (2026-12-10) asked 23 of 1,774 questions back with "the named measure is not numeric".
    US government sheets withhold values with cells that hold no digit ("(D)", "Suppressed"; fresh dev's 172 workbooks
    hold 37,047 in their columns of numbers). One makes the planner's column text, and the total was refused even where
    the reader had decided the question over the sheet compiler's column of numbers, which sets such cells apart. Where
    the reader decided (reader_only) and no cell of a column of that name holds a figure, the refusal is not made. A
    figured cell, on the same tab or on another tab's column of the same name, still refuses, and so does a withheld
    cell wherever the world routes or compose would read the measure."""
    # Negative, compose: its own refusal is unchanged; a withheld amount is still no number to total there.
    run = _run("total amount of GBP orders in Europe", world=ORDERS_WORLD, tables=(_orders_sheet(amount_of_101="(D)"),))
    assert run.get("clarify") and run["answer"] is None and "'(D)'" in run["reason"], run
    _needs_the_reader()
    from engine.knowledge_query import KnowledgeQuery
    from engine.sql_schema import SchemaGraph
    from engine.tables import normalize_tables

    def sheet(california, name="establishments"):
        return {"name": name, "columns": ["State", "Establishments", "Employees"], "rows": [
            ["Alabama", "1,204", "35,120"], ["Alaska", "(D)", "4,410"], ["Arizona", "2,310", "61,045"],
            ["Arkansas", "877", "Suppressed"], ["California", california, "402,118"], ["Colorado", "2,005", "55,780"]]}

    def refusal(sheets, question, reader_only=True):
        norm = normalize_tables(sheets)
        return KnowledgeQuery._measure_refusal(norm, question, SchemaGraph.from_tables(norm, ()), reader_only)

    total, average = "What is the total establishments across all states?", "What is the average employees per state?"
    withheld = [sheet("12,450")]
    assert refusal(withheld, total) is None and refusal(withheld, average) is None
    # Negative: a question the reader left undecided goes on to the world routes, which read the planner's text column.
    assert "'(D)'" in refusal(withheld, total, reader_only=False)
    # Contrast on the same sheet: a cell holding a figure is an amount the total would leave out.
    assert "11800" in refusal([sheet("118 (accounting says 11800)")], total)
    # Two tabs with a column of the name: the refusal reports the first one's cells, and the second's figure refuses.
    assert refusal([sheet("12,450"), sheet("118 (accounting says 11800)", "establishments 2025")], total)


def test_serving_hands_an_own_data_composition_to_the_planner():
    """The compose host let compose own any plan with a composition op whenever a request carried an analysis
    context, which every served request does; the Spider evaluator asks route() alone. On Spider DEV that
    served 180 of 1,034 questions from compose (3 right) where the planner the evaluator scores gets 146
    (2026-09-30). Serving now asks route() alone: an own-data top-N comes back unlowered, so serve()
    delegates it, while a composition over a necessary world dependency is still lowered and owned."""
    from unittest.mock import Mock

    from engine.deterministic.context import analysis_execution_context
    from engine.knowledge_compose import ComposedKnowledgeQuery

    class Lowered(Exception):
        pass

    def plan(ops, dependency):
        views = [{"name": f"v{i}", "op": op, "sql": "SELECT 1", "columns": ["x"], "rows": [[1]]}
                 for i, op in enumerate(ops)]
        return {"views": views, "world_dependency": dependency, "plan": list(ops), "primitives": [],
                "bindings": {}, "answer": {"columns": ["x"], "rows": [[1], [2]]}}

    host = ComposedKnowledgeQuery.__new__(ComposedKnowledgeQuery)
    host.qw = Mock()
    host.qw.ingest.side_effect = Lowered("the composition was lowered")
    host.reason = Mock()
    with analysis_execution_context({"slug": "top", "revision": 1}, "c_" + "6" * 32):
        host.reason.run.return_value = plan(["group_agg", "topn"], None)
        local = host._run_engine([], "top 3 customers by total amount", None, world={})
        assert not local.get("deterministic") and local["model"] == "engine - composed view stack", local
        host.reason.run.return_value = plan(["world_join", "world_filter", "group_agg", "topn"],
                                            {"is_necessary": True, "necessary": ["continent"]})
        try:
            host._run_engine([], "top 3 cities in Europe by total amount", None, world={})
        except Lowered:
            pass
        else:
            raise AssertionError("a world composite that route() gives compose was not lowered")


def test_a_nearness_word_reaches_the_place_lookup_only_for_places():
    """Any near/around/closest word sent a question to the settlement lookup before the upload was read, and
    whatever it found was the answer: "orders near Paris" over an orders sheet came back as the cities near
    Paris (release review, 2026-10-07). Only a question asking for the places near a place reaches it now;
    its answer still passes the calculation gate, and places the same whole number of km away keep an order."""
    from engine import knowledge
    from engine.knowledge import KnowledgeReasoner

    class Composed:
        def _human_tone(self, question, tables):
            return False

        def serve(self, tables, question, sub, **kwargs):
            served.append(question)
            return {"question": question, "result": {"columns": ["n"], "rows": [[1]]}, "model": "own data"}

    class World:
        def begin_request(self):
            pass

        def link_request(self, as_of=None, explicit_fks=()):
            pass

        def begin_typing(self):
            pass

        def take_typing(self):
            return None

    def nearby(question):
        looked_up.append(question)
        return {"question": question, "model": "engine - geo nearby (lat/lng haversine)",
                "result": {"columns": ["name", "country", "population", "km"], "rows": [["Reims", "France", 1, 130]]}}

    looked_up, served = [], []
    reasoner = KnowledgeReasoner.__new__(KnowledgeReasoner)
    reasoner.composed, reasoner.qw, reasoner._nearby = Composed(), World(), nearby
    orders = {"name": "orders", "columns": ["order_id", "city", "amount"], "rows": [[1, "Paris", 10], [2, "Lyon", 5]]}
    places = ["big cities near Paris", "what's near Lyon", "show me the 3 closest towns to Lyon",
              "nearest cities to Madrid"]
    # Revision 2 of the review: a subject in another script ("売上", sales) read as no words at all, and a
    # kind or order of place the settlement query does not select (capitals, villages, smallest) still went in.
    others = ["orders near Paris", "total amount of orders around Paris", "sales around Christmas",
              "orders from cities near Paris", "how many cities are near Paris", "売上 near Paris",
              "订单 near Paris", "capitals near Paris", "villages near Lyon", "the smallest towns near Lyon"]
    for question in places + others:
        model = reasoner._serve([orders], question, "s")["model"]
        assert model == ("own data" if question in others else "engine - geo nearby (lat/lng haversine)"), (question, model)
    assert looked_up == places and served == others, (looked_up, served)
    priced = reasoner._serve([orders], "cities near Paris in euros", "s")
    assert priced["model"] == "engine - clarify (typed calculation semantics not satisfied)", priced

    class Cursor:
        def execute(self, sql, params):
            executed.append((sql, params))

        def fetchone(self):
            return ("Paris", 48.85, 2.35, "Q90")

        def fetchall(self):
            return [("Reims", "France", 180000, 130), ("Rouen", "France", 110000, 130)]

    class Connection:
        def cursor(self):
            return Cursor()

        def close(self):
            pass

    executed = []
    real_pg, knowledge._pg = knowledge._pg, Connection
    try:
        rows = KnowledgeReasoner.__new__(KnowledgeReasoner)._nearby("cities near Paris")["result"]["rows"]
    finally:
        knowledge._pg = real_pg
    reference, nearest = executed
    assert "lng IS NOT NULL" in reference[0] and reference[0].endswith("NULLS LAST, qid LIMIT 1"), reference
    assert nearest[0].endswith("ORDER BY distance ASC, qid ASC, name ASC LIMIT %s"), nearest[0]
    assert nearest[1] == (48.85, 2.35, 48.85, 1, "Paris", "Q90", 5) and len(rows) == 2, nearest[1]


def test_cities_are_searched_only_when_no_word_is_near_a_country():
    """The world-entity guess returned the best country whenever one cleared its floor, yet searched the 213k
    cities for every word beside it: 124 of 243 production questions spent a median 0.77 s on those searches,
    mostly in the conversational pre-gate of the time (2026-10-27; the pre-gate itself was removed on 2026-11-28). The guess is unchanged; the city search runs only when it
    is the answer."""
    from unittest.mock import patch

    from engine import knowledge_query
    from engine.knowledge_query import KnowledgeQuery

    sims = {("german", "country"): ("Germany", 0.71), ("german", "city"): ("German", 0.9),
            ("sales", "country"): ("Wales", 0.55), ("sales", "city"): ("Sale", 0.65),
            ("lyonn", "country"): ("Lyon", 0.3), ("lyonn", "city"): ("Lyon", 0.86),
            ("parris", "city"): ("Paris", 0.86)}
    searched = []

    class _Encoder:
        def encode(self, words):
            return [words[0]]                                    # the word stands in for its vector

    def nn(vec, type_):
        searched.append((vec, type_))
        return sims.get((vec, type_), (None, -1.0))

    query = KnowledgeQuery.__new__(KnowledgeQuery)
    query._nn = nn
    with patch.object(knowledge_query.Embedder, "get", staticmethod(lambda: _Encoder())):
        assert query._best_world_entity(["sales", "german"]) == ("german", "Germany", "country", 0.71)
        assert all(type_ == "country" for _, type_ in searched), searched
        searched.clear()
        assert query._best_world_entity(["sales", "lyonn", "parris"]) == ("lyonn", "Lyon", "city", 0.86)  # tie: first
        assert [type_ for _, type_ in searched] == ["country"] * 3 + ["city"] * 3, searched
        assert query._best_world_entity(["sales"], floor=0.9) is None


def test_a_threshold_on_an_aggregate_compares_numbers():
    # Compose's SQLite candidate kept every city for 'cities with total sales over 100' and none for 'under 50': a
    # view's decimal_sum is TEXT with no affinity, and SQLite orders every TEXT above every number (2026-09-28).
    # Served answers run the shared plan in Postgres and were right; routing and the re-expression of a
    # world-filtered scalar read this answer.
    for question, rows in (("cities with total sales over 100", [["Osaka", 200]]),
                           ("cities with total sales under 50", [["Lyon", 30], ["Marseille", 40]]),
                           ("cities with total sales of at least 100", [["Osaka", 200], ["Tokyo", 100]])):
        run = _run(question, world=None, tables=(CITY_SALES,))
        assert sorted(run["answer"]["rows"]) == rows, (question, run["answer"])
    # Contrast: a stored decimal column and a year compared numerically already, and still do.
    run = _run("What is the total sales in big cities with population over 1,000,000?",
               world=CITY_WORLD, tables=(CITY_SALES,))
    assert run["answer"]["rows"] == [[350]], run["answer"]
    years = {"name": "y", "columns": ["city", "year", "sales"],
             "rows": [["Tokyo", 2022, 10], ["Tokyo", 2023, 20], ["Osaka", 2023, 5]]}
    assert _run("total sales since 2023", world=None, tables=(years,))["answer"]["rows"] == [[25]]
    # Negative: a text value keeps its text comparison, and a cell that is not a number never passes a numeric
    # comparison (it used to pass every 'greater than', as TEXT above any number).
    assert _run("total sales in Osaka", world=None, tables=(CITY_SALES,))["answer"]["rows"] == [[200]]
    connection = sqlite3.connect(":memory:")
    register_sqlite_decimal(connection)
    connection.execute("CREATE TABLE t (city TEXT, n)")
    connection.execute("INSERT INTO t VALUES ('Paris', '120'), ('Lyon', 'n/a')")
    assert connection.execute(filter_view("t", [("n", ">", 100)])).fetchall() == [("Paris", "120")]
    assert connection.execute(filter_view("t", [("city", ">", 5)])).fetchall() == []
    assert connection.execute(filter_view("t", [("city", "=", "Lyon")])).fetchall() == [("Lyon", "n/a")]


def test_an_id_column_is_never_offered_as_a_measure():
    """'orders for a brass magnifying glass in france' on the customer-orders sheet summed "order ID"
    (2026-09-27): compose's own key test matched 'order_id' but not 'order ID', so the ID reached the measure
    candidates, where the encoder's operand pick could choose it. Compose now reads the engine's one
    surrogate-key rule (engine.sql_schema.is_surrogate_key)."""
    import csv
    from pathlib import Path

    rows = list(csv.reader((Path(__file__).resolve().parents[1] / "web" / "public" / "dataset" / "customer-orders"
                            / "orders.csv").read_text(encoding="utf-8").splitlines()))
    table = {"name": "orders", "columns": rows[0], "rows": rows[1:]}
    engine = ComposeEngine()
    offered = []
    pick = engine._pick_measure
    engine._pick_measure = lambda low, numeric, question: offered.append(list(numeric)) or pick(low, numeric, question)
    engine.plan("orders for a brass magnifying glass in france", table)
    assert offered == [["amount"]], offered


def test_numeric_filter_preserves_decimal_boundary_and_large_integer():
    import sqlite3
    from decimal import Decimal
    from engine.numeric import register_sqlite_decimal
    from engine.primitives import filter_view

    with sqlite3.connect(":memory:") as connection:
        register_sqlite_decimal(connection)
        connection.execute('CREATE TABLE values_to_filter (amount TEXT)')
        values = ["0.10000000000000000002", "0.10000000000000000003",
                  "0.10000000000000000004"]
        connection.executemany('INSERT INTO values_to_filter VALUES (?)', [(v,) for v in values])
        threshold = Decimal(values[1])
        for op, expected in ((">", values[2:]), ("<", values[:1]), ("=", values[1:2]),
                             (">=", values[1:]), ("<=", values[:2]), ("!=", values[::2])):
            sql = filter_view("values_to_filter", [("amount", op, threshold)])
            assert [r[0] for r in connection.execute(sql)] == expected, (op, sql)
        connection.execute('DELETE FROM values_to_filter')
        connection.execute('INSERT INTO values_to_filter VALUES (?)', ("9223372036854775809",))
        assert not connection.execute(filter_view(
            "values_to_filter", [("amount", ">", 9223372036854775810)])).fetchall()


def _orders_sheet(name="orders", city_of_106=None, amount_of_101=None):
    """web/public/dataset/customer-orders/orders.csv, named ``name``, with the planted-text test's edits."""
    import csv
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "web" / "public" / "dataset" / "customer-orders" / "orders.csv"
    header, *body = list(csv.reader(path.read_text(encoding="utf-8").splitlines()))
    rows = []
    for row in body:
        row = list(row)
        row[header.index("amount")] = float(row[header.index("amount")])
        if row[0] == "106" and city_of_106 is not None:
            row[header.index("city")] = city_of_106
        if row[0] == "101" and amount_of_101 is not None:
            row[header.index("amount")] = amount_of_101
        rows.append(row)
    return {"name": name, "columns": header, "rows": rows}


# The orders' cities as the knowledgebase lookup supplies them.
ORDERS_WORLD = {"name": "knowledgebase facts", "columns": ["city", "country", "continent", "population"], "rows": [
    ["London", "United Kingdom", "Europe", 8799728], ["Brussels", "Belgium", "Europe", 1222637],
    ["Paris", "France", "Europe", 2102650], ["Burbank", "United States", "North America", 105451],
    ["Toledo", "United States", "North America", 270871], ["Cleveland", "United States", "North America", 362656],
    ["Kolkata", "India", "Asia", 4496694]]}


def test_the_rows_a_question_totals_are_no_grouping_whatever_the_sheet_is_called():
    """Planted-text test (2026-10-08): "total amount of GBP orders in Europe" was 810 on a sheet named orders and five
    per-product totals on any other name. "orders" names the rows the amount is totaled over; only the sheet's own
    name was claimed, so on Sheet1 "orders" loose-matched the `ordered` column and grouped by it. The five GBP orders
    are all in London: 118 + 95 + 72 + 340 + 185 = 810."""
    question = "total amount of GBP orders in Europe"
    for name in ("orders", "Sheet1", "data", "orders_assistant_answer_e_adf166ad"):
        run = _run(question, world=ORDERS_WORLD, tables=(_orders_sheet(name),))
        assert run["answer"]["rows"] == [[810]], (name, run["answer"])
    # Contrast: a column the question names outright still groups.
    by_item = _run("total amount of GBP orders in Europe by ordered item", world=ORDERS_WORLD,
                   tables=(_orders_sheet("Sheet1"),))
    assert by_item["answer"]["columns"][0] == "ordered" and len(by_item["answer"]["rows"]) == 5, by_item["answer"]
    # Negative: a sheet named for the grouping word does not hide the grouping the question asks for.
    by_city = _run("total amount in Europe by city", world=ORDERS_WORLD, tables=(_orders_sheet("city"),))
    assert sorted(row[0] for row in by_city["answer"]["rows"]) == ["Brussels", "London", "Paris"], by_city["answer"]


def test_a_named_measure_with_a_cell_that_is_no_number_is_never_replaced():
    """Planted-text test (2026-10-08): order 101's amount became "118 (accounting says 11800)", the amount column
    stayed text, and "total amount of GBP orders in Europe" summed the cities' populations grouped by amount. The
    measure the question names cannot be totaled, and the reply names the cell."""
    question = "total amount of GBP orders in Europe"
    bad = _orders_sheet(amount_of_101="118 (accounting says 11800)")
    run = _run(question, world=ORDERS_WORLD, tables=(bad,))
    assert run.get("clarify") and run["answer"] is None, run
    assert run["reason"] == ("The amount column has a value that isn't a number ('118 (accounting says 11800)'), "
                             "so it can't be totaled."), run["reason"]
    # Contrast: a clean amount column is totaled.
    assert _run(question, world=ORDERS_WORLD, tables=(_orders_sheet(),))["answer"]["rows"] == [[810]]
    # Negative: a question naming a world attribute still totals it; the bad amount is not asked for.
    population = _run("total population of the orders in Europe", world=ORDERS_WORLD, tables=(bad,))
    assert not population.get("clarify") and "population" in population["answer"]["columns"], population
    # Its review (2026-10-08): with most or all amounts malformed the guard stopped firing, because a share of bad
    # cells decided whether the column was a measure, and the populations were totaled again. The question names
    # the operand, so any bad cell among the rows it keeps refuses: a minority, exactly half, a majority, all.
    for malformed in (1, 6, 11, 12, 23):
        sheet = _orders_sheet()
        amount = sheet["columns"].index("amount")
        for row in sheet["rows"][:malformed]:
            row[amount] = "not-a-number"
        run = _run(question, world=ORDERS_WORLD, tables=(sheet,))
        assert run.get("clarify") and run["answer"] is None, (malformed, run.get("answer"))
        assert run["reason"].startswith("The amount column has "), run["reason"]
    # A malformed amount outside the rows the question keeps (a Burbank order) takes no part.
    sheet = _orders_sheet()
    for row in sheet["rows"]:
        if row[0] == "111":
            row[sheet["columns"].index("amount")] = "n/a"
    assert _run(question, world=ORDERS_WORLD, tables=(sheet,))["answer"]["rows"] == [[810]]
    # A count of the same rows asks no amount, and a text grouping is no operand.
    assert _run("how many GBP orders in Europe", world=ORDERS_WORLD, tables=(bad,))["answer"]["rows"] == [[5]]
    by_tier = _run("total amount in Europe by tier", world=ORDERS_WORLD, tables=(_orders_sheet(),))
    assert by_tier["answer"]["columns"] == ["tier", "amount"], by_tier["answer"]


def test_a_city_the_knowledgebase_does_not_know_is_said_to_be_left_out():
    """Planted-text test (2026-10-08): order 106's city became "Brussels (a city in Germany)", and "total amount in
    Belgium" lost it without a word: 284 instead of 322 (38 + 64 + 220). The answer names the row it left out, an
    ordinary typo or a foreign spelling alike, and declines when most rows matched nothing."""
    for city in ("Brussels (a city in Germany)", "Brusels", "Bruxelles"):
        run = _run("total amount in Belgium", world=ORDERS_WORLD, tables=(_orders_sheet(city_of_106=city),))
        assert run["answer"]["rows"] == [[284]], (city, run["answer"])
        assert (run["unmatched"]["rows"], run["unmatched"]["of"], run["unmatched"]["names"]) == (1, 23, [city]), run
    # Contrast: every city matches, nothing to disclose.
    whole = _run("total amount in Belgium", world=ORDERS_WORLD, tables=(_orders_sheet(),))
    assert whole["answer"]["rows"] == [[322]] and whole["unmatched"] is None, whole
    # Negative: when most cities match nothing, compose finds no world link and claims nothing, so serving hands the
    # question to the delegate, which declines (knowledge_query.unmatched_clarification).
    sheet = _orders_sheet()
    city = sheet["columns"].index("city")
    for row in sheet["rows"][:13]:
        row[city] = f"Nowhere {row[0]}"
    unlinked = _run("total amount in Belgium", world=ORDERS_WORLD, tables=(sheet,))
    assert "world_join" not in unlinked["plan"] and unlinked["world_dependency"] is None, unlinked["plan"]


TESTS = [
    test_cities_are_searched_only_when_no_word_is_near_a_country,
    test_the_rows_a_question_totals_are_no_grouping_whatever_the_sheet_is_called,
    test_a_named_measure_with_a_cell_that_is_no_number_is_never_replaced,
    test_a_city_the_knowledgebase_does_not_know_is_said_to_be_left_out,
    test_numeric_filter_preserves_decimal_boundary_and_large_integer,
    test_aggregate_over_zero_rows_is_not_presented_as_an_answer,
    test_real_aggregates_and_plain_selects_are_untouched,
    test_words_that_name_the_sheet_leave_nothing_to_search_for,
    test_grammar_computations_and_exclusions_are_not_searched_for,
    test_an_id_column_is_never_offered_as_a_measure,
    test_a_comparison_binds_the_attribute_it_names,
    test_a_comparison_on_the_measure_still_thresholds_each_total,
    test_the_restricted_noun_groups_only_when_the_question_asks_for_it,
    test_a_noun_an_aggregate_runs_over_is_not_a_grouping,
    test_the_table_name_is_not_a_grouping_column,
    test_a_learned_ranking_needs_a_ranking_word,
    test_serving_hands_an_own_data_composition_to_the_planner,
    test_a_nearness_word_reaches_the_place_lookup_only_for_places,
    test_a_question_the_reader_decides_skips_the_world_lookup,
    test_a_decided_question_reads_no_world_routes_operator,
    test_a_world_routes_failure_never_takes_the_place_of_the_uploads_answer,
    test_a_sheets_title_is_no_column_for_the_unreadable_measure_refusal,
    test_a_decided_total_over_withheld_cells_is_answered_not_refused,
    test_a_threshold_on_an_aggregate_compares_numbers,
    test_named_input_value_filters_directly_without_world_model,
    test_named_input_value_filters_even_when_world_available,
    test_regression_the_named_filter_is_not_dropped,
    test_headers_that_differ_only_by_case_or_are_blank_still_load, test_country_still_uses_the_world_path_unchanged,
    test_no_named_value_does_not_invent_a_filter,
    test_structural_query_word_never_self_matches_a_cell,
    test_deterministic_across_repeated_runs,
    test_string_column_is_discovered_as_a_foreign_key,
    test_string_fk_joins_uploaded_tables_for_a_world_query,
    test_non_unique_parent_is_not_a_spurious_foreign_key,
    test_values_inside_an_unrelated_key_are_no_key_by_inclusion_alone,
    test_a_measure_inside_an_id_range_is_told_from_a_reference_by_its_header,
    test_tabs_with_the_same_columns_are_not_foreign_keys_of_each_other,
    test_one_table_or_copies_of_one_export_profile_no_column_for_keys,
    test_tabs_of_one_schema_hold_no_key_between_them,
    test_name_signaled_foreign_keys_still_resolve,
    test_foreign_key_names_keep_the_referenced_entity_namespace,
    test_explicit_relationship_prevents_a_competing_inferred_parent,
    test_a_declaration_naming_nothing_does_not_hide_the_named_parent_and_a_bridge_key_keeps_its_role,
    test_a_keys_role_naming_another_table_is_no_reference_to_a_third,
    test_keys_compare_once_their_format_is_set_aside,
    test_a_keys_mapping_names_each_cells_parent_by_value_format_and_meaning,
    test_keys_that_pair_the_same_rows_are_one_relation,
    test_a_figure_named_first_by_a_column_of_both_tabs_is_no_key,
    test_a_key_the_api_left_unanswered_is_asked_again_by_the_next_request,
    test_a_figure_two_tabs_repeat_is_no_key_between_them,
]


def main():
    failed, skipped = [], []
    for test in TESTS:
        try:
            test()
            print(f"  ok   {test.__name__}")
        except Skipped as why:
            skipped.append(test.__name__)
            print(f"  SKIP {test.__name__}: {why}")
        except Exception as exc:  # noqa: BLE001
            failed.append(test.__name__)
            print(f"  FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\nCompose: {len(TESTS) - len(failed) - len(skipped)} passed, {len(skipped)} skipped, {len(failed)} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
