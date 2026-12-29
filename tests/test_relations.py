"""Hermetic tests of the keys between a request's tables (engine/relations.py: discover_fks, key_probabilities,
key_mapping, relate): the key head on the values' shares, the shape of both columns and their names, the Decisions
API's closed question where the head is silent, and declared keys merged with them. The Decisions API's answers are
read from the record (tests/recorded.py). A test of the key head's own probabilities skips on a bundle that ships no
head (engine/data/key_head.json absent: relations.key_head() is None), as skipped, never counted as passed.

Run:  python -m tests.test_relations
"""
from __future__ import annotations

import sys
import types
from decimal import Decimal

from engine import relations

# A STRING foreign key (the sample demo): orders.customer holds a NAME, not a number, and references customers.name.
CUSTOMERS = {"name": "customers", "columns": ["customer ID", "name", "city"],
             "rows": [[1, "Holmes", "London"], [2, "Clouseau", "Paris"], [3, "Lupin", "Paris"]]}
ORDERS_FK = {"name": "orders", "columns": ["order ID", "customer", "ordered", "amount"],
             "rows": [[101, "Holmes", "Pipe", 100], [102, "Clouseau", "Coat", 310],
                      [103, "Lupin", "Hat", 180], [104, "Holmes", "Cap", 20]]}


class Skipped(Exception):
    """A test that cannot run here, said so in the summary: never counted as passed."""


def discover_fks(tables):
    """The keys an equi-join reads, as (child, child column, parent, parent column): relations.discover_fks without
    the keys that join only through their mapping (``mapped``)."""
    return [(fk["from_table"], fk["from_col"], fk["to_table"], fk["to_col"])
            for fk in relations.discover_fks(tables) if not fk["mapped"]]


def _head():
    """The key head, or Skipped on a bundle that ships none (Option 1: the Decisions API decides every key)."""
    head = relations.key_head()
    if head is None:
        raise Skipped("no key head in this bundle (engine/data/key_head.json)")
    return head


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


def test_string_column_is_discovered_as_a_foreign_key():
    # A foreign key is a referential INCLUSION, not a numeric type. orders.customer (a NAME) is included in
    # the unique customers.name key, so it IS a foreign key despite the column names differing.
    fks = discover_fks([CUSTOMERS, ORDERS_FK])
    assert ("orders", "customer", "customers", "name") in fks, fks


def test_non_unique_parent_is_not_a_spurious_foreign_key():
    # The guard against 'any two tables that share string values join': a candidate parent column that REPEATS
    # is not a unique key, so it is NOT an FK target even under full value inclusion. No key -> no join.
    a = {"name": "a", "columns": ["tag", "amount"], "rows": [["x", 1], ["y", 2], ["x", 3]]}
    b = {"name": "b", "columns": ["tag", "note"], "rows": [["x", "p"], ["y", "q"], ["x", "r"]]}  # tag repeats
    assert discover_fks([a, b]) == [], discover_fks([a, b])


def test_values_inside_an_unrelated_key_are_no_key_by_inclusion_alone():
    """A repeating measure, flag or category whose few values fall inside an unrelated unique key (adversarial
    verification): the key head alone takes none of them as a key (each under its threshold, however fully its values
    are included), and leaves each to the Decisions API's closed question, which reads the tables (engine/relations.py
    decide_keys). On tables this small, six rows of 1 to 3 inside ids 1 to 4, neither the head (0.92) nor the API
    (0.75, recorded) tells the quantity from a warehouse id: the old name rule rejected it, and on Spider's and BIRD's
    held-out databases it found fewer keys and more wrong ones (DECISIONS.md, 2026-11-30)."""
    from engine.relations import ASK_FLOOR, VALUE_FLOOR, key_probabilities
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
        assert probability < _head().threshold, (pair, probability)
        assert probability < ASK_FLOOR or value >= VALUE_FLOOR, (pair, held[pair])


def test_a_measure_inside_an_id_range_is_told_from_a_reference_by_its_header():
    """Six order lines whose units (1 to 3) all fall inside the customers' ids (1 to 4), and the same six with a
    customer id of the same values: by their values the two columns are one. The key head reads what the child's header
    says of itself (engine/relations.py KeyHead.reference, the feature child_reference): the reference is a key by
    the head alone, the measure is not, and the header reading stands lower for the measure. Before that reading the
    head fitted on the judged keys held BIRD's sales.quantity -> customers.customerid at 0.86 and cars' data.horsepower
    -> price.id at 0.95, and the regression suite's order_items.qty -> warehouse.wh_id at 0.98 (2026-12-03)."""
    from engine.relations import FEATURES, key_pairs, key_probabilities
    customers = {"name": "customers", "columns": ["id", "name"], "rows": [[1, "Holmes"], [2, "Clouseau"], [3, "Lupin"], [4, "Poirot"]]}
    lines = [[101, 1, 100], [102, 2, 310], [103, 3, 180], [104, 1, 20], [105, 2, 5], [106, 3, 7]]
    measure = {"name": "orders", "columns": ["order_id", "units", "amount"], "rows": lines}
    reference = {"name": "orders", "columns": ["order_id", "customer_id", "amount"], "rows": lines}
    threshold = _head().threshold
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
    head = relations._HEAD
    relations._HEAD = types.SimpleNamespace(threshold=0.95)      # a bundle with a key head (bge-m3's)
    try:
        assert found({**held, ("sites", "Site", "sites 2025", "Site"): (0.99, 1.0, 1.0)}) == county_keys
        # below the head's threshold it is a candidate the API would be asked about: it is not asked
        assert found({**held, ("sites", "Site", "sites 2025", "Site"): (0.5, 1.0, 1.0)}) == county_keys
        assert not any(asks for asks in asked), asked
        # contrast: the same probability between tables of two schemas is taken, or asked about
        assert ("sites", "Site", "counties", "County") in found({("sites", "Site", "counties", "County"): (0.99, 1.0, 1.0)})
        found({("sites", "Site", "counties", "County"): (0.5, 1.0, 1.0)})
        assert asked[-1] == {("sites", "Site"): [("counties", "County")]}, asked[-1]
    finally:
        relations._HEAD = head
    # With no head (Gemini Embedding 2's bundle) the API decides every key: the counties are asked about, the tab of
    # the same schema never.
    asked.clear()
    found({**{key: (None, 1.0, 1.0) for key in county_keys}, ("sites", "Site", "sites 2025", "Site"): (None, 1.0, 1.0)})
    assert asked and all(("sites 2025", "Site") not in asks and ("sites", "Site") not in asks for asks in asked), asked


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
    from engine.relations import key_probabilities
    warehouses = {"name": "warehouses", "columns": ["id", "label"], "rows": [[1, "N"], [2, "S"], [3, "E"]]}
    events = {"name": "events", "columns": ["event_id", "unrelated_id"],
              "rows": [[10, 1], [11, 1], [12, 2]]}
    assert key_probabilities([warehouses, events])[("events", "unrelated_id", "warehouses", "id")][0] < _head().threshold
    # Qualifying prefixes and camel case still name the final entity role.
    ships = {"name": "ships", "columns": ["id", "name"], "rows": [[1, "One"], [2, "Two"], [3, "Three"]]}
    for column in ("caused_by_ship_id", "homeShipId", "shipid"):
        events = {"name": "events", "columns": ["event_id", column], "rows": [[10, 1], [11, 1], [12, 2]]}
        edges = relationships([warehouses, ships, events])
        assert any(edge["from_col"] == column and edge["to_table"] == "ships" for edge in edges), edges
        assert not any(edge["from_table"] == "events" and edge["to_table"] == "warehouses" for edge in edges), edges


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
    assert format_key("2024-01-05") == format_key("1/5/2024") == format_key("5/1/2024", day_first=True) == "d2024-01-05"
    assert format_key("C-001 ") == format_key("c001") == format_key(" C 001")
    assert format_key("東京") == "t東京" and format_key("Müller") == format_key("MÜLLER")
    assert format_key("C-001") != format_key("C-002") and format_key("Lyon") != format_key("Lyons")
    assert format_key("") is None and format_key(None) is None and format_key("  ") is None
    # A cell that reads as a number with a million digits keys by its text: printing it exhausted memory (a BIRD
    # training database, 2026-11-30).
    assert format_key("1e999999") == "t1e999999" and format_key("1E-999999") == "t1e999999"


def test_a_key_of_days_is_read_in_the_order_its_column_writes_them():
    """Sales dated "12/05/2022" and "05/12/2022" beside a calendar of ISO days joined each to the other's: every cell was
    read month first though "24/03/2022" of the same column shows the day first (2026-12-25)."""
    from engine.relations import key_mapping
    calendar = {"name": "days", "columns": ["Date", "Holiday"], "rows": [["2022-03-24", "no"], ["2022-05-12", "yes"], ["2022-12-05", "no"]]}
    edge = {"from_table": "sales", "from_col": "Day", "to_table": "days", "to_col": "Date"}
    for cells, mapping in ((("24/03/2022", "12/05/2022", "05/12/2022"), {"24/03/2022": "2022-03-24", "12/05/2022": "2022-05-12", "05/12/2022": "2022-12-05"}),
                           (("3/24/2022", "12/5/2022", "5/12/2022"), {"3/24/2022": "2022-03-24", "12/5/2022": "2022-12-05", "5/12/2022": "2022-05-12"})):
        sales = {"name": "sales", "columns": ["Day", "Amount"], "rows": [[cell, i] for i, cell in enumerate(cells)]}
        assert dict(key_mapping([sales, calendar], edge)) == mapping, cells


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
    edges = discover_fks([enrollment, premium])
    assert edges and all(edge[1] == edge[3] == "State Name" for edge in edges), edges
    assert [(e["from_col"], e["to_col"]) for e in relate([enrollment, premium])["fks"]] == [("State Name", "State Name")]



def test_the_key_question_shows_the_parent_rows_that_hold_the_childs_values():
    """Where no head takes a key (Gemini Embedding 2's bundle) the Decisions API decides it from the rows the call shows.
    Each table showed its first rows: orders naming products 4,950 to 5,000 beside a table of 5,001 products showed
    products 0 to 7, no row the orders name, and the API took no key though the products hold every value the orders
    name (tests/test_master_ingest.py's tail-only reference, 2026-12-13). A candidate parent now shows first its rows
    holding the values of the child's shown rows, as the key compares them once their format is set aside, in its own
    order; contrast: the child shows its first rows, and a parent holding none of them its first."""
    from engine import llm
    products = {"name": "product", "columns": ["product", "price"],
                "rows": [[f"K{n:05d}", n % 7] for n in range(5001)]}
    orders = {"name": "orders", "columns": ["order", "product"],
              "rows": [[n, f"k{n:05d} "] for n in range(4950, 5001)]}
    seen = []

    def decide(state, questions):
        seen.append(state)
        return types.SimpleNamespace(fields={name: {"p1": 0.9, "none": 0.1} for name in questions})

    held = llm.decide
    llm.decide = decide
    relations._DECIDED.clear()
    try:
        found = relations.decide_keys([orders, products], {("orders", "product"): [("product", "product")]})
        shown = {table["name"]: table["rows"] for table in seen[-1]["tables"]}
        assert shown["orders"] == [[str(n), f"k{n:05d} "] for n in range(4950, 4958)], shown["orders"]
        assert [row[0] for row in shown["product"]] == [f"K{n:05d}" for n in range(4950, 4958)], shown["product"]
        assert found == {("orders", "product"): ("product", "product", 0.9)}, found
        # contrast: a parent holding none of the child's shown values shows its first rows
        far = {"name": "orders", "columns": ["order", "product"], "rows": [[1, "Z99"]]}
        relations.decide_keys([far, products], {("orders", "product"): [("product", "product")]})
        assert [row[0] for row in {t["name"]: t["rows"] for t in seen[-1]["tables"]}["product"]] == \
            [f"K{n:05d}" for n in range(8)]
    finally:
        llm.decide = held
        relations._DECIDED.clear()


def test_a_thing_several_tabs_list_is_keyed_to_one_of_the_lists():
    """A workbook's products, their prices and what is in stock, each product once on each tab, and sales that name them
    (made up, 2026-12-29): the Decisions API split every child's answer between the lists of the products, no share reached
    DECIDE_FLOOR, no tab was tied to another, and "what did we take in sales altogether?" was answered 37, the units, for
    1,396.50. The shares here are the ones it gave. A child is keyed to its likeliest parent where that one and the
    candidates that list the same things reach the floor together. Contrastive: a child whose parent reached it alone is
    keyed as it was, beside a list that takes the rest. Negative: orders whose numbers stand among two tables' ids, which name
    nothing of each other, stay undecided, also where the API holds one of the two a key into the other at a few hundredths and
    none less likely still (SAME_FLOOR), and so does a child that most likely names none of them. The order the tabs stand in
    changes no such answer."""
    import re

    from engine import llm
    if relations.key_head() is not None:
        raise Skipped("the key head decides these keys itself")

    def keys(tables, answers):
        """What discover_fks takes where the API answers each child table's one question by ``answers`` ({child: {parent: share}})"""
        def decide(state, questions):
            fields = {}
            for name, question in questions.items():
                said = answers[re.search(r'column "[^"]*" of table "([^"]*)"', question["instructions"]).group(1)]
                share = {option: next((p for parent, p in said.items() if told.endswith(f'of table "{parent}"')), 0.0) for option, told in question["criteria"].items() if option != "none"}
                fields[name] = {**share, "none": 1.0 - sum(share.values())}
            return types.SimpleNamespace(fields=fields)
        held, llm.decide = llm.decide, decide
        relations._DECIDED.clear()
        try:
            return {(key["from_table"], key["from_col"], key["to_table"], key["to_col"]) for key in relations.discover_fks(tables)}
        finally:
            llm.decide = held
            relations._DECIDED.clear()
    names = ["Lantern", "Kettle", "Tent", "Ladle", "Rope"]
    products = {"name": "Products", "columns": ["Product", "Category"], "rows": [[name, kind] for name, kind in zip(names, ("Camping", "Kitchen", "Camping", "Kitchen", "Climbing"))]}
    prices = {"name": "Prices", "columns": ["Product", "Unit price"], "rows": [[name, price] for name, price in zip(names[::-1], (48.5, 6.25, 129.5, 34.5, 21.75))]}
    stock = {"name": "Stock", "columns": ["Product", "On hand"], "rows": [[name, held] for name, held in zip(names[2:] + names[:2], (3.5, 75.5, 14.5, 40.5, 22.5))]}
    sales = {"name": "Sales", "columns": ["Product", "Units"], "rows": [[name, units] for name, units in zip([*names, *names], (4.5, 1.5, 3.5, 6.5, 12.5, 2.5, 5.5, 7.5, 1.25, 9.5))]}
    said = {"Sales": {"Products": 0.501, "Prices": 0.252, "Stock": 0.234}, "Stock": {"Products": 0.531, "Prices": 0.455},
            "Prices": {"Products": 0.631, "Stock": 0.357}, "Products": {"Prices": 0.591, "Stock": 0.398}}
    wanted = {("Sales", "Product", "Products", "Product"), ("Stock", "Product", "Products", "Product"), ("Prices", "Product", "Products", "Product"), ("Products", "Product", "Prices", "Product")}
    assert keys([products, prices, stock, sales], said) == wanted, keys([products, prices, stock, sales], said)
    alone = {**said, "Sales": {"Products": 0.7, "Prices": 0.2, "Stock": 0.09}}
    assert keys([products, prices, stock, sales], alone) == wanted, "a parent the API was sure of is taken as it was"
    customers = {"name": "customers", "columns": ["id", "name"], "rows": [[n, f"Person {n}"] for n in range(1, 6)]}
    regions = {"name": "regions", "columns": ["id", "region"], "rows": [[n, f"Region {n}"] for n in range(1, 6)]}
    orders = {"name": "orders", "columns": ["ref", "weight"], "rows": [[n, n + 0.5] for n in (1, 2, 3, 4, 5, 1, 2, 3)]}
    ids = {"orders": {"customers": 0.5, "regions": 0.45}, "customers": {"regions": 0.04}, "regions": {"customers": 0.03}}
    assert keys([orders, customers, regions], ids) == set(), "two tables numbered alike list no same things"
    assert keys([orders, customers, regions], {**ids, "orders": {"customers": 0.9}}) == {("orders", "ref", "customers", "id")}
    depots = {"name": "depots", "columns": ["id", "depot"], "rows": [[n, f"Depot {n}"] for n in range(1, 6)]}
    unlikely = {**ids, "customers": {"regions": 0.06, "depots": 0.92}, "depots": {"customers": 0.02}}
    for tabs in ([orders, customers, regions, depots], [depots, regions, customers, orders]):
        assert keys(tabs, unlikely) == {("customers", "id", "depots", "id")}, "one in sixteen beside none at one in fifty says nothing of two lists"
    for tabs in ([sales, stock, prices, products], [stock, sales, products, prices]):
        tied = {(child, parent) for child, _of, parent, _into in keys(tabs, said)}
        assert ("Sales", "Products") in tied and {frozenset(pair) for pair in tied} == {frozenset(pair) for pair in (("Sales", "Products"), ("Stock", "Products"), ("Prices", "Products"))}, tied
    assert keys([products, prices, stock, sales], {**said, "Sales": {"Products": 0.3, "Prices": 0.2, "Stock": 0.1}}) == wanted - {("Sales", "Product", "Products", "Product")}


def test_a_kept_key_answer_is_another_transports_never():
    """An answer about a key is kept by its body and the transport that answered it. It was kept by the transport's id: in
    the release image (build c7526be6, Python 3.11) a test's second transport took the address of its first, gone, and was
    given the first one's choice of a key where it answered none. Two transports given one id (as two objects at one
    address are) answer apart; contrast: the same transport asked again is answered from what was kept."""
    from unittest.mock import patch

    from engine import llm
    from tests.test_answer import FakeTransport
    orders = {"name": "orders", "columns": ["order_id", "customer_id"], "rows": [[1, "C1"], [2, "C2"], [3, "C1"]]}
    customers = {"name": "customers", "columns": ["customer_id", "name"], "rows": [["C1", "Ann"], ["C2", "Bo"]]}
    asks = {("orders", "customer_id"): [("customers", "customer_id")]}
    held = llm.DECISIONS_TRANSPORT
    relations._DECIDED.clear()
    try:
        with patch("builtins.id", lambda _object: 7):
            chose = FakeTransport(lambda name, question, state: {"p1": 0.9})
            llm.DECISIONS_TRANSPORT = chose
            assert relations.decide_keys([orders, customers], asks) == {("orders", "customer_id"): ("customers", "customer_id", 0.9)}
            declined = FakeTransport(lambda name, question, state: {"none": 0.9})
            llm.DECISIONS_TRANSPORT = declined
            assert relations.decide_keys([orders, customers], asks) == {}, "another transport's kept answer was given"
            assert len(declined.bodies) == 1
            llm.DECISIONS_TRANSPORT = chose
            assert relations.decide_keys([orders, customers], asks) and len(chose.bodies) == 1, "a kept answer was asked again"
    finally:
        llm.DECISIONS_TRANSPORT = held
        relations._DECIDED.clear()


def test_a_key_that_picks_one_of_several_is_no_restatement():
    """Each city names its country and a country names its capital by the city's number: the second key pairs no row the
    first does not, and was dropped as restating it, so "what is the capital of Tanzania" was answered "3306" (the
    generated sweep, 2026-12-25). A key stands where the key beside it pairs its rows with others too: a country's
    capital, a department's manager, a team's captain. Contrastive: a key that pairs the very rows another does, each
    with that one alone, restates it still, whichever tab it stands on."""
    from engine.relations import _one_relation_per_pairing
    countries = {"name": "countries", "columns": ["Code", "Country", "Capital"], "rows": [["TZ", "Tanzania", 3306], ["JP", "Japan", 1532], ["PE", "Peru", 2890]]}
    cities = {"name": "cities", "columns": ["ID", "City", "Code"], "rows": [[3305, "Dar es Salaam", "TZ"], [3306, "Dodoma", "TZ"], [1532, "Tokyo", "JP"], [1533, "Osaka", "JP"], [2890, "Lima", "PE"]]}
    tables = [countries, cities]
    order = {(t["name"], c): (i, j) for i, t in enumerate(tables) for j, c in enumerate(t["columns"])}
    best = {("cities", "Code"): (0.99, "countries", "Code", 1.0), ("countries", "Capital"): (0.97, "cities", "ID", 1.0)}
    assert _one_relation_per_pairing(tables, best, order) == best
    # one city a country: the capital is the country's one city, which its own Code says already
    alone = {**cities, "rows": [row for row in cities["rows"] if row[0] in (3306, 1532, 2890)]}
    assert list(_one_relation_per_pairing([countries, alone], best, order)) == [("cities", "Code")]


def test_one_value_another_tab_does_not_hold_ends_no_key():
    """Sales of nine customers, one of whom nobody listed: 8 of 9 of the sales' customers are held, under VALUE_FLOOR, the
    key was never asked about, and "which customer has the most sales" had no name to give (made-up sheets, 2026-12-25). A
    column that names its parents over and over is asked about with one of its values missing. Contrastive: two of nine
    missing, or one of four, ask nothing, and a column of different cells is no such list: the first sale of each
    customer, one of whom has none."""
    from engine import relations
    customers = {"name": "customers", "columns": ["ID", "Name"], "rows": [[100 + n, f"Person {n}"] for n in range(8)]}

    def asked(buyers, listed=customers):
        sales = {"name": "sales", "columns": ["Sale", "Customer"], "rows": [[f"s{n}", buyer] for n, buyer in enumerate(buyers)]}
        held, seen = relations.decide_keys, []
        relations.decide_keys = lambda _tables, asks: seen.append(dict(asks)) or {}
        try:
            relations._discover_fks([sales, listed], 0.9)
        finally:
            relations.decide_keys = held
        return seen[-1]
    if relations.key_head() is not None:
        raise Skipped("the key head weighs these keys itself")
    eight, wanted = [100 + n for n in range(8)], {("sales", "Customer"): [("customers", "ID")]}
    assert asked([*eight, *eight, 190]) == wanted and asked([*eight, 190, 191, *eight]) == {}, asked([*eight, *eight, 190])
    assert asked([100, 101, 102, 190, 100, 101]) == {} and asked([100, 101, 102, 103, 190, 100]) == wanted
    # each customer once, all but one with a first sale on the other tab: each sale is asked about, no customer
    few = {"name": "customers", "columns": ["Name", "First sale"], "rows": [[f"Person {n}", f"s{n}"] for n in range(5)] + [["Person 9", "none"]]}
    assert asked([100 + n for n in range(5)], few) == {("sales", "Sale"): [("customers", "First sale")]}


def test_a_column_that_names_other_lines_of_its_own_table_is_a_key_into_it():
    """"Who is Rosa Diaz's boss?" was answered "E11" (made-up sheets, 2026-12-25): "Reports to" holds the Staff ID of the
    person's boss, and no key within one tab was looked for. The Decisions API is asked of each column whose different
    values are cells of another column that tells the table's lines apart, and shown the lines those values are of.
    Contrastive: a column another table's key already has is left to it, a column that says its own line's number again
    is no other line, and two of six values unheld ask nothing. Negative: an API that says none of them gives no key."""
    from engine import llm
    from tests.test_answer import FakeTransport
    rows = [["E10", "Nora Bell", "", 1], ["E11", "Omar Voss", "E10", 2], ["E12", "Pia Lund", "E10", 3], ["E14", "Rosa Diaz", "E11", 2], ["E15", "Sam Cole", "E11", 2], ["E18", "Vic Stone", "E12", 3]]
    staff = {"name": "staff", "columns": ["Staff ID", "Name", "Reports to", "Grade"], "rows": rows}

    def found(table, keys=(), answer="p0"):
        chose = FakeTransport(lambda name, question, state: {answer: 0.95})
        held, llm.DECISIONS_TRANSPORT = llm.DECISIONS_TRANSPORT, chose
        relations._DECIDED.clear()
        try:
            return relations.own_keys([table], keys), chose.bodies
        finally:
            llm.DECISIONS_TRANSPORT = held
            relations._DECIDED.clear()
    key = {"from_table": "staff", "from_col": "Reports to", "to_table": "staff", "to_col": "Staff ID", "conf": 0.95}
    keys, bodies = found(staff)
    assert keys == [key] and [list(body["questions"]) for body in bodies] == [["k2"]], (keys, bodies)
    assert sorted(bodies[0]["questions"]["k2"]["criteria"]) == ["none", "p0"], "the staff's numbers alone tell every line apart and hold the bosses'"
    assert found(staff, [{"from_table": "staff", "from_col": "Reports to", "to_table": "heads", "to_col": "ID"}]) == ([], [])
    again = {**staff, "columns": ["Staff ID", "Name", "Badge", "Grade"], "rows": [[row[0], row[1], row[0], row[3]] for row in rows]}
    assert found(again) == ([], []), "a badge that is the line's own number"
    strays = {**staff, "rows": [[*row[:2], boss, row[3]] for row, boss in zip(rows, ("E90", "E10", "E91", "E11", "E12", "E92"))]}
    assert found(strays) == ([], [])
    none, bodies = found(staff, answer="none")
    assert none == [] and len(bodies) == 1
    # one boss who is on no line of the list ("None", a head office's number) ends no key
    stray = {**staff, "rows": [[*row[:2], boss, row[3]] for row, boss in zip([*rows, ["E19", "Wes Pike", "E12", 1]], ("None", "E10", "E11", "E12", "E14", "E14", "E10"))]}
    assert found(stray)[0] == [key]


REGIONS = ["East", "West"]
PEOPLE = {"name": "people", "columns": ["Region", "Name", "Customer ID", "Tier"],
          "rows": [[region, f"Person {n}", f"K{n}", tier] for n in range(1, 6) for region, tier in zip(REGIONS, ("Gold", "Silver"))]}


def _buyers(pairs, columns=("Order", "customer_id", "REGION", "Amount"), twice=True):
    """A tab of orders that names each (customer, region) of ``pairs``, twice over."""
    return {"name": "orders", "columns": list(columns), "rows": [[f"A{n}", *pair, 7 * n + 3] for n, pair in enumerate([*pairs, *(pairs if twice else ())])]}


def test_two_columns_key_a_table_no_column_names_a_line_of():
    """A workbook of orders by region keys its customers by id and region, a customer standing once a region they buy in:
    no column of the customers names a line alone, so no key was found and "the names of the 3 customers who spent the
    most in the West region" were their ids (the generated sweep over linked tabs, 2026-12-25). The key is named by the
    column that tells more of the customers' lines apart, wherever it stands."""
    pairs = [(row[2], row[0]) for row in PEOPLE["rows"]]
    orders = _buyers(pairs)
    key = {"from_table": "orders", "from_cols": ("customer_id", "REGION"), "to_table": "people", "to_cols": ("Customer ID", "Region"),
           "conf": 1.0, "inclusion": 1.0}
    assert relations.paired_keys([orders, PEOPLE], []) == relations.paired_keys([PEOPLE, orders], []) == [key]
    # a tenth of the pairs may be missing from the customers, and an order may name none
    strays = _buyers([*pairs, ("K9", "North"), (None, "West"), ("K2", None)])
    found, = relations.paired_keys([strays, PEOPLE], [])
    assert found["from_cols"] == key["from_cols"] and found["conf"] == 0.91, found
    # where the first column is another key's, the key goes by the second
    accounts = {"from_table": "orders", "from_col": "customer_id", "to_table": "accounts", "to_col": "id"}
    found, = relations.paired_keys([orders, PEOPLE], [accounts])
    assert (found["from_cols"], found["to_cols"]) == (("REGION", "customer_id"), ("Region", "Customer ID")), found
    # each column keys one table: the one that holds more of the pairs, and the other goes by the column left
    fewer = {"name": "credit", "columns": ["Customer ID", "Region", "Limit"], "rows": [[row[2], row[0], 5] for row in PEOPLE["rows"]]}
    fewer["rows"][3][0] = "K7"
    found = relations.paired_keys([fewer, orders, PEOPLE], [])
    assert [(edge["to_table"], edge["from_cols"], edge["conf"]) for edge in found if edge["from_table"] == "orders"] \
        == [("people", ("customer_id", "REGION"), 1.0), ("credit", ("REGION", "customer_id"), 0.9)], found


def test_two_columns_are_no_key_where_they_name_no_line_or_one_column_does():
    pairs = [(row[2], row[0]) for row in PEOPLE["rows"]]
    orders = _buyers(pairs)

    def people(**changed):
        return {**PEOPLE, **changed}

    none = {
        "a key relates the two tables already": ([orders, PEOPLE], [{"from_table": "orders", "from_col": "customer_id", "to_table": "people", "to_col": "Name"}]),
        "either way": ([orders, PEOPLE], [{"from_table": "people", "from_cols": ("Name", "Tier"), "to_table": "orders", "to_cols": ("Order", "Amount")}]),
        "a line a pair on both: the same things side by side": ([_buyers(pairs, twice=False), PEOPLE], []),
        "a customer standing twice in one region": ([orders, people(rows=[*PEOPLE["rows"][:-1], ["East", "Person 1", "K1", "Bronze"]])], []),
        "a customer with no region": ([orders, people(rows=[*PEOPLE["rows"][:-1], [None, "Person 5", "K5", "Gold"]])], []),
        "a fifth of the pairs missing": ([_buyers([*pairs, ("K6", "North"), ("K7", "North"), ("K8", "North")]), PEOPLE], []),
        "a column that names each line alone": ([_buyers(pairs[::2]), people(rows=PEOPLE["rows"][::2])], []),
        "other headers": ([_buyers(pairs, ("Order", "Buyer", "REGION", "Amount")), PEOPLE], []),
        "a header two columns have": ([_buyers(pairs), people(columns=["Region", "region", "Customer ID", "Tier"])], []),
        "tabs of one schema": ([people(name="orders", rows=[*PEOPLE["rows"], *PEOPLE["rows"]]), PEOPLE], []),
    }
    for why, (tables, keys) in none.items():
        assert relations.paired_keys(tables, keys) == [], why
    # a measure with decimals names no line; whole numbers (a year) may
    figures = {"name": "rates", "columns": ["Year", "Zone", "Rate"], "rows": [[2020 + n % 5, "ab"[n // 5], 1.5 + n % 4 / 10] for n in range(10)]}
    trips = {"name": "trips", "columns": ["Trip", "Year", "Zone", "Rate"], "rows": [[f"T{n}", *figures["rows"][n % 10]] for n in range(20)]}
    found, = relations.paired_keys([trips, figures], [])
    assert set(found["from_cols"]) == {"Year", "Zone"} and found["from_cols"][0] == "Year", found
    assert relations.paired_keys([{**trips, "columns": ["Trip", "Year", "Place", "Rate"]}, figures], []) == [], "a rate names a year's line by chance"


TESTS = [
    test_a_key_that_picks_one_of_several_is_no_restatement,
    test_one_value_another_tab_does_not_hold_ends_no_key,
    test_a_column_that_names_other_lines_of_its_own_table_is_a_key_into_it,
    test_two_columns_key_a_table_no_column_names_a_line_of,
    test_two_columns_are_no_key_where_they_name_no_line_or_one_column_does,
    test_a_kept_key_answer_is_another_transports_never,
    test_string_column_is_discovered_as_a_foreign_key,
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
    test_a_key_of_days_is_read_in_the_order_its_column_writes_them,
    test_a_keys_mapping_names_each_cells_parent_by_value_format_and_meaning,
    test_keys_that_pair_the_same_rows_are_one_relation,
    test_a_figure_named_first_by_a_column_of_both_tabs_is_no_key,
    test_a_key_the_api_left_unanswered_is_asked_again_by_the_next_request,
    test_a_figure_two_tabs_repeat_is_no_key_between_them,
    test_the_key_question_shows_the_parent_rows_that_hold_the_childs_values,
    test_a_thing_several_tabs_list_is_keyed_to_one_of_the_lists,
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
    print(f"\nRelations: {len(TESTS) - len(failed) - len(skipped)} passed, {len(skipped)} skipped, {len(failed)} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
