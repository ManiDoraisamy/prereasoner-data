"""The connected catalog (engine/program/connected.py) and the request's links that feed it (engine/prepared.py
RequestLinks, connected_workbook; engine/tables.py select_query). Hermetic: the request's database is a scratch one whose
mapping and knowledgebase tables the test writes itself, as production's world layer (engine/knowledge_bridges.py
request_links) holds them; engine.llm.DECISIONS_TRANSPORT is a fake and the stock reader's backbone a hashed fake
(tests/test_answer.py), so nothing reaches a network, a model file or Postgres.

usage: python -X utf8 -m tests.test_connected"""
from __future__ import annotations

import dataclasses
import json
import re
import sys
from pathlib import Path

from engine.prepared import (MAPPING_KNOWLEDGEBASE, EntityLink, KeyLink, MoneyLink, PlaceLink, RequestLinks, connected_workbook, current_database,
                             mapping_name, prepared_workbook, scratch_database)
from engine.program.catalog import CatalogTable
from engine.program.closed import NONE, value_set_scores
from engine.program.connected import ARROW, LINK_MIN_CELLS, Link, Upload, conversion_targets, linked_columns, links_on
from engine.program.store import RequestTables, sql_table, text_column
from engine.tables import TableQuery, normalize_tables
from tests.test_answer import FakeTransport, _option, _use_fake_reader, _with_transport
from tests.test_deterministic_emitters import assert_one_query

ORDERS = {"name": "orders", "columns": ["Customer", "City", "Amount", "Currency"],
          "rows": [["Ann", "Paris", "100", "EUR"], ["Bob", "Lyon", "50", "EUR"], ["Cy", "Tokyo", "2000", "JPY"],
                   ["Di", "Osaka", "3000", "JPY"], ["Ed", "Atlantis", "10", "EUR"]]}
CUSTOMERS = {"name": "customers", "columns": ["Customer", "Tier"],
             "rows": [["Ann", "Gold"], ["Bob", "Silver"], ["Cy", "Gold"], ["Di", "Bronze"], ["Ed", "Gold"]]}
BRIDGE = mapping_name("orders", "City", "city", "qid")     # the City column's mapping into the knowledgebase
AS_OF = "2026-11-18"
PUBLISHED = "2026-11-16"          # the day the yen's AS_OF rate was published: the knowledgebase carries it forward
SUNDAY = "2026-11-15"             # a day the knowledgebase holds a rate on (Friday the 13th's) that the ECB published none on
PLACE = PlaceLink("orders", "City", 1, "city", BRIDGE, True, 5, 4)
KEY = KeyLink("orders", "Customer", 0, "customers", "Customer", 0)
MONEY = MoneyLink("orders", 3, None, (2,), ("rate_to_gbp", "rate_to_usd"), AS_OF)


def _links(place=PLACE, keys=(KEY,), money=(MONEY,), entities=()):
    return RequestLinks({"orders": tuple(ORDERS["columns"]), "customers": tuple(CUSTOMERS["columns"])}, (place,) if place else (), tuple(entities),
                        tuple(keys), tuple(money))


def _knowledgebase(database, tokyo=13_960_000):
    """The mapping and the knowledgebase rows production's world layer would hold for ORDERS' cities and currencies."""
    c = database.connection
    assert database.replace_mapping("orders", "City", "city", "qid", MAPPING_KNOWLEDGEBASE,
                                    [("Paris", "city", "Q90", "France", "Q515", None, ""), ("Lyon", "city", "Q456", "France", "Q515", None, ""),
                                     ("Tokyo", "city", "Q1490", "Japan", "Q515", None, ""), ("Osaka", "city", "Q35765", "Japan", "Q515", None, "")]) == BRIDGE
    c.execute('CREATE TABLE knowledgebase."city" ("qid" TEXT, "country" TEXT, "population" REAL)')
    c.executemany('INSERT INTO knowledgebase."city" VALUES (?, ?, ?)',
                  [("Q90", "Q142", 2_100_000), ("Q456", "Q142", 520_000), ("Q1490", "Q17", tokyo), ("Q35765", "Q17", 2_750_000)])
    c.execute('CREATE TABLE knowledgebase."country" ("qid" TEXT, "name" TEXT, "continent" TEXT, "currency" TEXT, "population" REAL)')
    c.executemany('INSERT INTO knowledgebase."country" VALUES (?, ?, ?, ?, ?)',
                  [("Q142", "France", "Q46", "EUR", 68_000_000), ("Q17", "Japan", "Q48", "JPY", 124_000_000)])
    c.execute('CREATE TABLE knowledgebase."_labels" ("qid" TEXT, "label" TEXT)')
    c.executemany('INSERT INTO knowledgebase."_labels" VALUES (?, ?)', [("Q46", "Europe"), ("Q48", "Asia")])
    # one row per currency and day, its publication day in updated_at (db/sync/build_exchange_rate.py): the yen's as-of
    # rate is the 16th's carried forward, as over a weekend, a holiday or a day read before the ECB publishes; the yen
    # holds no row on the 17th, which test_a_date_columns_rates_are_loaded_for_the_days_its_cells_are_read_as reads,
    # and none on the 16th itself: a request holds the days its lines read (engine/prepared.py load_rates), so a
    # carried rate's publication day is a day it holds no row for
    c.execute('CREATE TABLE knowledgebase."exchange_rate" ("currency_code" TEXT, "date" TEXT, "rate_to_usd" REAL, "rate_to_gbp" REAL, '
              '"updated_at" TEXT)')
    c.executemany('INSERT INTO knowledgebase."exchange_rate" VALUES (?, ?, ?, ?, ?)',
                  [("EUR", AS_OF, 1.1, 0.85, AS_OF), ("JPY", AS_OF, 0.0067, 0.0052, PUBLISHED), ("EUR", "2026-11-17", 1.0, 0.8, "2026-11-17"),
                   ("EUR", SUNDAY, 1.1, 0.85, "2026-11-13")])
    c.commit()


def _tables(customers=CUSTOMERS, orders=ORDERS, others=()):
    return normalize_tables([orders, customers, *others])


def _connected(target=None, customers=CUSTOMERS, links=None, tokyo=13_960_000, orders=ORDERS, others=()):
    """(plain key, plain preparation, connected key, connected preparation) on a fresh scratch database."""
    _use_fake_reader()
    tables = _tables(customers, orders, others)
    with scratch_database() as database:
        _knowledgebase(database, tokyo)
        key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
        connected_key, connected = connected_workbook(key, plain, links or _links(), database.connection, target)
        return key, plain, connected_key, connected


def _names(catalog, table_id="t0"):
    return [column.name for column in catalog.table(table_id).columns]


def _column(catalog, name, table_id="t0"):
    table = catalog.table(table_id)
    position = _names(catalog, table_id).index(name)
    return table.texts[position], table.numbers[position]


# ------------------------------------------------------------------------------------------------------- positive
def test_a_place_column_reaches_its_country_continent_currency_and_population() -> None:
    _key, plain, _connected_key, connected = _connected()
    assert _names(plain.catalog) == ["Customer", "City", "Amount", "Currency"], _names(plain.catalog)
    names = _names(connected.catalog)
    # the country's currency is reached too (test_a_currency_the_knowledgebase_holds_of_a_place_is_not_its_lines_currency),
    # but here the sheet's own Currency states it on every line the mapping matches, so it is not added again
    assert names[:7] == ["Customer", "City", "Amount", "Currency", f"City{ARROW}country", f"City{ARROW}population",
                         f"City{ARROW}country{ARROW}continent"], names
    assert f"City{ARROW}country{ARROW}currency" not in names, names
    countries, _ = _column(connected.catalog, f"City{ARROW}country")
    continents, _ = _column(connected.catalog, f"City{ARROW}country{ARROW}continent")
    _, population = _column(connected.catalog, f"City{ARROW}population")
    assert countries == ["France", "France", "Japan", "Japan", None], countries     # a cell no mapping row matches reaches nothing
    assert continents == ["Europe", "Europe", "Asia", "Asia", None], continents
    assert population[2] == 13_960_000.0
    assert _names(plain.catalog) == ["Customer", "City", "Amount", "Currency"], "the workbook's own catalog is never changed"
    print("  PASS  a place column reaches its country, continent, currency and population")


def test_a_state_reaches_its_population_and_an_element_its_symbol_atomic_number_and_mass() -> None:
    """A state reaches its population (knowledgebase."States") and an element its symbol, atomic number and mass
    (knowledgebase."Elements"); with them in the workbook the reader can take one, and a question that needs them
    reaches the knowledgebase by its reading, not by a word of the question."""
    _use_fake_reader()
    offices = {"name": "offices", "columns": ["State", "Staff"],
               "rows": [["Texas", "12"], ["California", "30"], ["Ohio", "7"], ["Gondor", "1"]]}
    samples = {"name": "samples", "columns": ["Element", "Grams"],
               "rows": [["Hydrogen", "2"], ["Helium", "4"], ["Lithium", "6"]]}
    tables = normalize_tables([offices, samples])
    state_map = mapping_name("offices", "State", "u_s_state", "name")
    element_map = mapping_name("samples", "Element", "Elements", "name")
    links = RequestLinks({"offices": tuple(offices["columns"]), "samples": tuple(samples["columns"])},
                         (PlaceLink("offices", "State", 0, "state", state_map, True, 4, 3),
                          PlaceLink("samples", "Element", 0, "element", element_map, True, 3, 3)))
    with scratch_database() as database:
        c = database.connection
        assert database.replace_mapping("offices", "State", "u_s_state", "name", MAPPING_KNOWLEDGEBASE,
                                        [(name, "state", name, "United States", "Q35657", None, "")
                                         for name in ("Texas", "California", "Ohio")]) == state_map
        assert database.replace_mapping("samples", "Element", "Elements", "name", MAPPING_KNOWLEDGEBASE,
                                        [(name, "element", name, None, "Q11344", None, "")
                                         for name in ("Hydrogen", "Helium", "Lithium")]) == element_map
        c.execute('CREATE TABLE knowledgebase."u_s_state" ("name" TEXT, "country" TEXT, "continent" TEXT)')
        c.executemany('INSERT INTO knowledgebase."u_s_state" VALUES (?, ?, ?)',
                      [(name, "Q30", "Q49") for name in ("Texas", "California", "Ohio")])
        c.execute('CREATE TABLE knowledgebase."_labels" ("qid" TEXT, "label" TEXT)')
        c.executemany('INSERT INTO knowledgebase."_labels" VALUES (?, ?)', [("Q30", "United States"), ("Q49", "North America")])
        c.execute('CREATE TABLE knowledgebase."States" ("name" TEXT, "population" INTEGER)')
        c.executemany('INSERT INTO knowledgebase."States" VALUES (?, ?)',
                      [("Texas", 29_145_505), ("California", 39_538_223), ("Ohio", 11_799_448)])
        c.execute('CREATE TABLE knowledgebase."Elements" ("name" TEXT, "symbol" TEXT, "atomic_number" INTEGER, "mass" REAL)')
        c.executemany('INSERT INTO knowledgebase."Elements" VALUES (?, ?, ?, ?)',
                      [("Hydrogen", "H", 1, 1.008), ("Helium", "He", 2, 4.002602), ("Lithium", "Li", 3, 6.94)])
        c.commit()
        key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
        _ck, connected = connected_workbook(key, plain, links, c, None)
    states = _names(connected.catalog, "t0")
    assert f"State{ARROW}population" in states and f"State{ARROW}country" in states, states
    _, population = _column(connected.catalog, f"State{ARROW}population", "t0")
    assert population == [29_145_505.0, 39_538_223.0, 11_799_448.0, None], population     # Gondor reaches nothing
    elements = _names(connected.catalog, "t1")
    assert elements[2:] == [f"Element{ARROW}symbol", f"Element{ARROW}atomic number", f"Element{ARROW}mass"], elements
    symbols, _ = _column(connected.catalog, f"Element{ARROW}symbol", "t1")
    _, numbers = _column(connected.catalog, f"Element{ARROW}atomic number", "t1")
    assert symbols == ["H", "He", "Li"] and numbers == [1.0, 2.0, 3.0], (symbols, numbers)
    print("  PASS  a state reaches its population, an element its symbol, atomic number and mass")


def test_a_key_and_what_it_reaches_hold_the_other_tables_values() -> None:
    """The connected catalog records which column holds another's values (Catalog.identities): the key holds the
    column it keys into and each column it reaches holds the column it was read from, so a decomposition binds an
    anti-join key on either side by its lineage (engine/program/store.py column_lineage). A place a link reaches is
    the knowledgebase's, never a request table's: it holds no request column's values. The plain workbook has none."""
    from engine.program.store import column_lineage, fold_column, text_column

    _key, plain, _connected_key, connected = _connected()
    names = _names(connected.catalog)
    tier = names.index(f"Customer{ARROW}Tier")
    identities = connected.catalog.identities
    assert identities[("t0", 0)] == ("t1", 0), identities
    assert identities[("t0", tier)] == ("t1", 1), identities
    assert not any(key[1] == names.index(f"City{ARROW}country") for key in identities if key[0] == "t0"), identities
    assert plain.catalog.identities == {}
    lineage = column_lineage(connected.catalog)
    assert lineage[("_t0", fold_column(tier))] == ("_t1", fold_column(1))
    assert lineage[("_t0", text_column(0))] == ("_t1", text_column(0))


def test_an_answer_names_a_column_a_key_reaches_by_its_sheets_header() -> None:
    """complex-promotions' fused answer named its customers "order_id → customer_id → customer_name" where the CSVs and
    the demo gate name the column customer_name. An answer names a column the request's key links reach by the header
    of the sheet column whose values it holds (Catalog.identities); a column reached in the knowledgebase keeps its path,
    and a sheet's own column keeps its own header even where it holds another table's values. A listing of several
    columns names each."""
    from engine.program.language import Col, Show
    from engine.program.output import answer_columns, header

    clients = {"name": "customers", "columns": ["Name", "Tier"], "rows": CUSTOMERS["rows"]}
    links = RequestLinks({"orders": tuple(ORDERS["columns"]), "customers": tuple(clients["columns"])}, (PLACE,), (),
                         (KeyLink("orders", "Customer", 0, "customers", "Name", 0),), (MONEY,))
    _key, _plain, _connected_key, connected = _connected(customers=clients, links=links)
    catalog = connected.catalog
    names = _names(catalog)
    tier, country = names.index(f"Customer{ARROW}Tier"), names.index(f"City{ARROW}country")
    assert catalog.identities[("t0", 0)] == ("t1", 0), catalog.identities
    assert header(catalog, Col("t0", tier)) == "Tier"
    assert header(catalog, Col("t0", country)) == f"City{ARROW}country"     # the knowledgebase's column: its path
    assert header(catalog, Col("t0", 0)) == "Customer"     # the sheet's own key, though it holds the customers' Name
    assert answer_columns(Show("t0", (Col("t0", 0), Col("t0", tier)), (), listing=True), catalog) == ("Customer", "Tier")
    assert answer_columns(Show("t0", (Col("t0", tier),), (), listing=True), catalog) == ("Tier",)
    print("  PASS  an answer names a column a key reaches by its sheet's header")


def test_a_key_reaches_the_other_tables_columns() -> None:
    _key, _plain, _connected_key, connected = _connected()
    tiers, _ = _column(connected.catalog, f"Customer{ARROW}Tier")
    assert tiers == ["Gold", "Silver", "Gold", "Bronze", "Gold"], tiers
    assert connected.linked == frozenset({("t0.0", "t1.0"), ("t1.0", "t0.0")}), connected.linked
    print("  PASS  a key reaches the other table's columns, and its two columns are linked for the value sets")


def test_a_currency_the_knowledgebase_holds_of_a_place_is_not_its_lines_currency() -> None:
    """messy81 and messy41 (served at 66348847): a roster's Loc and an order export's Shipping Country joined the
    knowledgebase by meaning, their country's currency was read as each line's, and an average salary or an average
    order total came back per currency where each sheet holds one. Only the sheet states its lines' currency: a column
    of its own codes, or one a key reaches in another of its tables (an account's currency). A place's currency is
    its country's."""
    from engine.program.index import index_of

    _use_fake_reader()
    plain_orders = {"name": "orders", "columns": ["Customer", "City", "Amount"], "rows": [row[:3] for row in ORDERS["rows"]]}
    accounts = {"name": "customers", "columns": ["Customer", "Currency"],
                "rows": [["Ann", "EUR"], ["Bob", "EUR"], ["Cy", "JPY"], ["Di", "JPY"], ["Ed", "EUR"]]}

    def connected_table(orders, customers, keys):
        tables = normalize_tables([orders, customers])
        links = RequestLinks({"orders": tuple(orders["columns"]), "customers": tuple(customers["columns"])}, (PLACE,), (), keys, ())
        with scratch_database() as database:
            _knowledgebase(database)
            key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
            _connected_key, connected = connected_workbook(key, plain, links, database.connection)
        table = connected.catalog.table("t0")
        return [column.name for column in table.columns], index_of(table)

    names, index = connected_table(plain_orders, CUSTOMERS, ())
    reached = names.index(f"City{ARROW}country{ARROW}currency")
    assert index.table.texts[reached][:4] == ["EUR", "EUR", "JPY", "JPY"], index.table.texts[reached]
    assert reached in index.table.knowledgebase and names.index("City") not in index.table.knowledgebase
    assert index.currency_column is None, (names, index.currency_column)
    names, index = connected_table(ORDERS, CUSTOMERS, ())
    assert index.currency_column == names.index("Currency"), "the sheet's own codes state its lines' currency"
    names, index = connected_table(plain_orders, accounts, (KeyLink("orders", "Customer", 0, "customers", "Customer", 0),))
    assert index.currency_column == names.index(f"Customer{ARROW}Currency"), (names, index.currency_column)
    print("  PASS  a currency the knowledgebase holds of a place is not its lines' currency; the sheet's own, or a key's, is")


def test_a_money_column_reads_in_the_target_currency_on_the_as_of_day() -> None:
    _key, _plain, _connected_key, connected = _connected("USD")
    names = _names(connected.catalog)
    assert f"Amount{ARROW}USD" in names and f"Amount{ARROW}GBP" not in names, names
    _, usd = _column(connected.catalog, f"Amount{ARROW}USD")
    assert usd == [110.0, 55.0, 13.4, 20.1, 11.0], "the knowledgebase's rate read by its decimal text: exact amounts"
    column = connected.catalog.table("t0").columns[names.index(f"Amount{ARROW}USD")]
    assert column.unit == "USD", "a converted column states its currency, so a total over it is one figure"
    assert conversion_targets(_links()) == ["GBP", "USD"]
    print("  PASS  a money column reads in the target currency, at the rate of its row's currency on the as-of day")


def test_the_sheets_are_told_as_the_engine_reads_them() -> None:
    """What each uploaded sheet holds (engine/tables.py sheets_held) comes from the workbook its questions are read on:
    a title over the header names the table and is no column, the total under the rows is no row, a second table of the
    sheet is told apart, a sheet goes by the name on its tab, and a saved reference table joined to the request is not
    one of the person's sheets. The first line of the upload, which named the columns before, reads "Sales by region"."""
    from engine.tables import csv_table, sheets_held

    def upload(name, shown, text):
        return {**csv_table(text, name), "display_name": shown}

    _use_fake_reader()
    titled = "Sales by region,,\n,,\nRegion,Units,Sales\nEast,2,10\nWest,3,25\nNorth,4,30\nTotal,9,65\n"
    tables = [upload("sales_us", "Sales (US)", titled),
              upload("q3_customers", "Q3 Customers", "Customer,City\nAva,Paris\nBen,Lyon\n"),
              {"name": "tiers", "columns": ["Tier", "Rate"], "rows": [["Gold", 2], ["Silver", 1]]}]
    held = _with_transport(FakeTransport(lambda *a: {}), lambda: sheets_held(tables, 2))
    assert held == [
        {"sheet": "Sales (US)", "tables": [{"title": "Sales by region", "rows": 3, "columns": ["Region", "Units", "Sales"], "lines": None}]},
        {"sheet": "Q3 Customers", "tables": [{"title": None, "rows": 2, "columns": ["Customer", "City"], "lines": None}]}], held

    # The total rows the importer sets aside from a tab are no sheet of the person's; a tab they named so themselves is.
    aside = {**upload("sales_us_summaries", "Sales (US) summaries", "Region,Units,Sales\nTotal,9,65\n"), "import": {"sourceSheet": "Sales (US)"}}
    own = {**aside, "import": {"sourceSheet": "Sales (US) summaries"}}
    for third, told in ((aside, ["Sales (US)"]), (own, ["Sales (US)", "Sales (US) summaries"])):
        both = _with_transport(FakeTransport(lambda *a: {}), lambda: sheets_held([{**tables[0], "import": {"sourceSheet": "Sales (US)"}}, third], 2))
        assert [sheet["sheet"] for sheet in both] == told, both

    # A table the reading finds no header over is told by its own lines: its columns have no names to give.
    for text, lines, rows in (("Task,Owner\n", [["Task", "Owner"]], 1), ("Task,Owner\nWrite,Ann\n", [["Task", "Owner"], ["Write", "Ann"]], 2),
                              (",,\n,Task,Owner\n", [["Task", "Owner"]], 1), ("1,2.5\n3,4\n5,6\n", [["1", "2.5"], ["3", "4"]], 3)):
        [sheet] = _with_transport(FakeTransport(lambda *a: {}), lambda: sheets_held([upload("todo", "To do", text)], 1))
        assert sheet == {"sheet": "To do", "tables": [{"title": None, "rows": rows, "columns": None, "lines": lines}]}, sheet


def test_a_date_columns_rates_are_loaded_for_the_days_its_cells_are_read_as() -> None:
    """A conversion joins each line's rate on the day the compiled workbook reads its date cell as, so the request's
    links take the date column and its days from the compiled table (engine/knowledge_bridges.py dated_column), not from
    the request schema's ISO test: a column written "11/17/2026", or ISO days with one "TBD", was no date there, and every
    line converted at the as-of day's rate (C2, 2026-12-14). A date-time's day is its day (messy21, 2026-12-13: matched
    whole, "2022-07-02 23:02:00" named no day and its lines fell out of every conversion). Each line then converts at
    its own day's rate, and a line whose currency has no rate that day is left out and named (C1)."""
    from engine.knowledge_bridges import dated_column
    from engine.program.connected import CONVERTED, unmatched
    from engine.program.language import Agg, Col
    from engine.program.names import SUM

    def orders(dates):
        return {"name": "orders", "columns": ["Customer", "Date", "Amount", "Currency"],
                "rows": [[row[0], day, row[2], row[3]] for row, day in zip(ORDERS["rows"], dates)]}

    _use_fake_reader()
    us = ["11/17/2026", "11/18/2026", "11/17/2026", "11/18/2026", "11/17/2026"]
    for dates, read in ((us, ["2026-11-17", "2026-11-18", "2026-11-17", "2026-11-18", "2026-11-17"]),
                        (["2026-11-17", "2026-11-18", "TBD", "2026-11-18", "2026-11-17"], ["2026-11-17", "2026-11-18", None, "2026-11-18", "2026-11-17"]),
                        (["2026-11-17 23:02:00", "2026-11-18T09:30:00Z", "2026-11-17", "2026-11-18", "2026-11-17"], None)):
        tables = normalize_tables([orders(dates), CUSTOMERS])
        _key, prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
        position, days = dated_column(prepared.catalog, "orders", orders(dates)["columns"])
        assert (position, days) == (1, {"2026-11-17", "2026-11-18"}), (dates, position, days)
        if read is not None:
            assert prepared.catalog.table("t0").days[1] == read, prepared.catalog.table("t0").days[1]
        schema, _colidx, _tables = TableQuery.schema(TableQuery.__new__(TableQuery), tables, [])
        if dates is us:     # the observed reason: the schema calls no column of these a date
            assert not any(column["is_date"] for column in schema if column["table"] == "orders"), schema
    tables = normalize_tables([orders(us), CUSTOMERS])
    assert dated_column(_with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(normalize_tables([ORDERS, CUSTOMERS])))[1].catalog,
                        "orders", ORDERS["columns"]) == (None, set()), "a table with no date column converts at the as-of day"
    dated = MoneyLink("orders", 3, 1, (2,), ("rate_to_gbp", "rate_to_usd"), AS_OF)
    links = RequestLinks({"orders": tuple(orders(us)["columns"]), "customers": tuple(CUSTOMERS["columns"])}, (), (), (), (dated,))
    with scratch_database() as database:
        _knowledgebase(database)
        key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
        _connected_key, usd = connected_workbook(key, plain, links, database.connection, "USD")
    names = _names(usd.catalog)
    _, amounts = _column(usd.catalog, f"Amount{ARROW}USD")
    assert amounts == [100.0, 55.0, None, 20.1, 10.0], "each line at its own day's rate: EUR 1.0 on the 17th, 1.1 on the 18th"
    missed = unmatched(usd.catalog, Agg(SUM, Col("t0", names.index(f"Amount{ARROW}USD")), "t0", ()))
    assert missed is not None and missed["entity"] == CONVERTED and missed["names"] == ["JPY"] and (missed["rows"], missed["of"]) == (1, 5), missed
    print("  PASS  a conversion dates each line as the compiled workbook reads its date cell, and names a line no rate reached")


def test_a_sheet_that_states_its_rates_is_read_at_its_own_rates() -> None:
    """A request that holds its own rate table, keyed by the money table's currency codes, is converted at the sheet's
    rates where it states the target (test_geo: 615 EUR at 1.08 and 100 GBP at 1.27 is 791.20 in USD, the uploaded
    sheet winning over the knowledgebase's rates); a target the sheet does not state is read at the knowledgebase's,
    and a code the sheet lists no rate for converts to nothing. The sheet's targets are offered beside the
    knowledgebase's."""
    sheet = (("USD", (("EUR", "1.08"), ("JPY", "0.0065"))),)
    money = MoneyLink("orders", 3, None, (2,), ("rate_to_gbp", "rate_to_usd"), AS_OF, sheet)
    _key, _plain, _connected_key, usd = _connected("USD", links=_links(money=(money,)))
    _, amounts = _column(usd.catalog, f"Amount{ARROW}USD")
    assert [None if value is None else round(value, 4) for value in amounts] == [108.0, 54.0, 13.0, 19.5, 10.8], amounts
    _key, _plain, _connected_key, gbp = _connected("GBP", links=_links(money=(money,)))
    _, pounds = _column(gbp.catalog, f"Amount{ARROW}GBP")
    assert [round(value, 4) for value in pounds] == [85.0, 42.5, 10.4, 15.6, 8.5], pounds     # the knowledgebase's
    partial = MoneyLink("orders", 3, None, (2,), ("rate_to_cad",), AS_OF, (("CAD", (("EUR", "1.5"),)),))
    _key, _plain, _connected_key, cad = _connected("CAD", links=_links(money=(partial,)))
    _, dollars = _column(cad.catalog, f"Amount{ARROW}CAD")
    assert dollars == [150.0, 75.0, None, None, 15.0], dollars     # JPY has no rate on the sheet
    assert conversion_targets(_links(money=(partial,))) == ["CAD"]
    # an amount no rate reaches is left out of a total in the target, and the answer says which (C1, 2026-12-14: the
    # total and its record said nothing, "each amount is read in CAD at its exchange rate")
    from engine.program.connected import CONVERTED, unmatched
    from engine.program.language import Agg, Col
    from engine.program.names import SUM
    from engine.tables import converted
    names = _names(cad.catalog)
    total = Agg(SUM, Col("t0", names.index(f"Amount{ARROW}CAD")), "t0", ())
    missed = unmatched(cad.catalog, total)
    assert missed is not None and missed["entity"] == CONVERTED and (missed["rows"], missed["of"]) == (2, 5), missed
    assert missed["column"] == "Amount" and missed["names"] == ["JPY"], "a line no rate reached is named by its currency code"
    assert unmatched(cad.catalog, Agg(SUM, Col("t0", names.index("Amount")), "t0", ())) is None, "the amounts as written leave none out"
    row = {"specification": "currency", "operation": "convert", "target": "CAD"}
    import engine.tables as tables_module
    held = tables_module.read_units
    tables_module.read_units = lambda query, catalog: frozenset({"CAD"})
    try:
        partly = converted(row, None, cad.catalog, missed)
        assert partly["reason"].endswith("2 of 5 had no rate and are left out")
        whole = converted(row, None, cad.catalog)
        assert whole["reason"] == "each amount is read in CAD at its exchange rate"
    finally:
        tables_module.read_units = held
    # V6 (the 2026-12-15 review): a conversion that left amounts out is partial, not satisfied, and is still served with
    # its currency and the lines it left out named, never asked back; one that left none out is satisfied
    from engine.answer_presentation import output_currency
    from engine.calculations import unserved
    assert (partly["status"], whole["status"]) == ("partial", "satisfied"), (partly, whole)
    assert not unserved(partly) and not unserved(whole) and unserved({"status": "unmet"}), "a partial conversion is served"
    assert output_currency({"calculations": [partly]}) == "CAD", "a partial conversion's answer names its currency"
    # only the lines the answer reads count: a no-rate amount its conditions pass by is no amount it left out, and a
    # condition on the converted amount itself does not hide one ("orders above 10 CAD": a JPY line holds no CAD)
    from engine.program.language import Compare, Equals
    from engine.program.names import GT
    amount = Col("t0", names.index(f"Amount{ARROW}CAD"))
    assert unmatched(cad.catalog, Agg(SUM, amount, "t0", (Equals(Col("t0", 0), "Ann"),))) is None, "Ann's amount had a rate"
    one = unmatched(cad.catalog, Agg(SUM, amount, "t0", (Equals(Col("t0", 0), "Cy"),)))
    assert one is not None and (one["rows"], one["of"]) == (1, 1) and one["names"] == ["JPY"], one
    above = unmatched(cad.catalog, Agg(SUM, amount, "t0", (Compare(amount, GT, 10.0),)))
    assert above is not None and (above["rows"], above["of"]) == (2, 5), above
    print("  PASS  a sheet that states its rates is read at its own rates")


def test_a_currency_the_conversation_states_reads_in_the_target_currency() -> None:
    """A table with no currency column whose amounts the conversation states are in euros (engine/dataset_semantics.py,
    "This is in euros") is a money link with that code (MoneyLink.code): every line is read at the euro's rate. Option
    1's connected path skipped the column the claim adds, and "what's in USD" was asked back (Chrome gate, 2026-12-13)."""
    stated = MoneyLink("orders", None, None, (2,), ("rate_to_gbp", "rate_to_usd"), AS_OF, code="EUR")
    _key, _plain, _connected_key, usd = _connected("USD", links=_links(money=(stated,)))
    _, amounts = _column(usd.catalog, f"Amount{ARROW}USD")
    assert amounts == [110.0, 55.0, 2200.0, 3300.0, 11.0], "each line exact, not a float's 110.00000000000001"
    assert usd.catalog.table("t0").columns[_names(usd.catalog).index(f"Amount{ARROW}USD")].unit == "USD"
    assert conversion_targets(_links(money=(stated,))) == ["GBP", "USD"]
    print("  PASS  a currency the conversation states reads in the target currency")


def test_no_figure_takes_a_money_column_and_its_conversion() -> None:
    """The Chrome gate's existing conversation (2026-12-11): "total amount of GBP orders in Europe" was read as "the total
    of amount plus amount → GBP" and answered 1,620 for 810. A reading that scores the plus sign paired any two measures it
    names, and a money column and its conversion hold one money in two currencies: their sum, difference or ratio line by
    line, or a peer set holding both, reads one amount twice. Contrast: the conversion is offered alone, and a measure the
    links reach that is no conversion still pairs with the money column."""
    from engine.program.decoder import Decoder
    from engine.program.index import TableIndex
    from engine.program.language import Across, Agg, Col, RowArithmetic, coordinates
    from engine.program.names import MINUS, OVER, PLUS, SUM
    from engine.program.scoring import Reading

    _key, _plain, _connected_key, connected = _connected("GBP")
    catalog = connected.catalog
    table = catalog.table("t0")
    names = _names(catalog)
    amount, pounds = names.index("Amount"), names.index(f"Amount{ARROW}GBP")
    population = next(at for at, name in enumerate(names) if name.endswith(f"{ARROW}population"))
    index = TableIndex(table)
    assert index.money_of == {pounds: amount}, index.money_of
    assert index.one_money((amount, pounds)) and not index.one_money((amount, population))
    a, b, c = Col(table.id, amount), Col(table.id, pounds), Col(table.id, population)

    def built(program) -> list:
        return Decoder(catalog).enumerate(Reading({name: 1.0 for name in coordinates(program, catalog.column_kind)}), k=50)[0]

    def holds(program, pair) -> bool:
        measure = getattr(program, "measure", None)
        held = ((measure.left, measure.right) if isinstance(measure, RowArithmetic) else measure.columns if isinstance(measure, Across) else ())
        return set(pair) <= set(held)

    for op in (PLUS, MINUS, OVER):
        pool = built(Agg(SUM, RowArithmetic(a, op, b), table.id))
        assert pool and not [program for program in pool if holds(program, (a, b))], (op, [p for p in pool if holds(p, (a, b))][:3])
    assert not [held for held in index.peer_sets if index.one_money(held)], index.peer_sets
    # contrast: the conversion alone, and the money column beside a reached measure that is no conversion
    assert [program for program in built(Agg(SUM, b, table.id)) if getattr(program, "measure", None) == b]
    assert [program for program in built(Agg(SUM, RowArithmetic(a, PLUS, c), table.id)) if holds(program, (a, c))]
    print("  PASS  no figure takes a money column and its conversion; each is offered on its own")


def test_the_calculation_registry_reads_a_program_by_the_requests_names() -> None:
    """The Decisions path's programs read store tables (_t0, c2_n), and the calculation registry reads the request's
    schema, so "total revenue in euros" on a sheet with no currency column asked "which currency are the amounts in"
    (the measure c1_n was no monetary column it knew) where production answered 350 with euros as the unit.
    engine/tables.py request_named gives the registry each store column by the request's table and header; a line's
    role stays as it is, and a column a link reaches keeps its path."""
    from engine.calculations import describe_computation
    from engine.program.language import Agg, Col, Equals
    from engine.program.lowering import to_query
    from engine.program.names import SUM
    from engine.program.store import request_name
    from engine.tables import request_named

    _key, plain, _connected_key, connected = _connected("USD")
    catalog = connected.catalog
    assert request_name(catalog, "_t0", "c2_n") == ("orders", "Amount")
    assert request_name(catalog, "_t0", "_role") == ("orders", "_role")
    usd = _names(catalog).index(f"Amount{ARROW}USD")
    assert request_name(catalog, "_t0", f"c{usd}_n") == ("orders", f"Amount{ARROW}USD")
    assert request_name(catalog, "orders", "Amount") == ("orders", "Amount"), "a request table's own name is kept"
    program = Agg(SUM, Col("t0", 2), "t0", (Equals(Col("t0", 3), "eur"),))
    named = request_named(describe_computation(to_query(program, catalog)), catalog)
    output = named.branches[0].outputs[0]
    assert [(column.table, column.name) for column in output.columns] == [("orders", "Amount")], output.columns
    assert {(fact.table, fact.column) for fact in named.branches[0].predicates} >= {("orders", "Currency")}, named.branches[0].predicates
    print("  PASS  the calculation registry reads a program by the request's names")


def test_the_request_tables_hold_the_reached_columns() -> None:
    _use_fake_reader()
    tables = _tables()
    with scratch_database() as database:
        _knowledgebase(database)
        key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
        _key, connected = connected_workbook(key, plain, _links(), database.connection, "USD")
        store = RequestTables(connected.catalog, database.connection)
        position = _names(connected.catalog).index(f"City{ARROW}country")
        store.ensure("t0", (position,))
        rows = database.connection.execute(f'SELECT "{text_column(position)}" FROM "{sql_table("t0")}" ORDER BY "_line"').fetchall()
        assert [row[0] for row in rows] == ["France", "France", "Japan", "Japan", None], rows
        held = {row[0] for row in database.connection.execute("SELECT name FROM sqlite_temp_master").fetchall()}
        assert not held, f"reach leaves no temporary table behind: {held}"
    print("  PASS  the request's tables hold the reached columns, and reading them leaves nothing behind")


def test_a_linked_value_is_read_as_one_across_the_key_and_its_column() -> None:
    names = ["value:t0.0=ann", "value:t1.0=ann", "value:t0.1=paris"]
    sets = {"saa": 0.3, "sab": 0.3, "sac": 0.1, "none": 0.3}      # {t0.0=ann}, {t1.0=ann}, {t0.1=paris}, ...
    linked = linked_columns([Upload("t0", 0, "t1", 0)])
    marginal = value_set_scores({}, names, sets)
    joined = value_set_scores({}, names, sets, linked)
    assert joined["value:t0.0=ann"] > marginal["value:t0.0=ann"] and joined["value:t1.0=ann"] > marginal["value:t1.0=ann"], (marginal, joined)
    assert joined["value:t0.1=paris"] == marginal["value:t0.1=paris"]
    print("  PASS  a value the key and its column both hold is read as one value")


# ---------------------------------------------------------------------------------------------------- contrastive
def test_an_answer_says_which_lines_its_link_matched_nothing_on() -> None:
    """A total "in France" reads City → country, which "Atlantis" reaches nothing on: that line is left out of the
    total, and the answer says so by its cell (engine/program/connected.py unmatched). Contrast: a total of the sheet's
    own Amount reads nothing a link reaches, and says nothing; negative: a reached column every line fills has no
    unmatched line."""
    from engine.program.connected import unmatched
    from engine.program.language import Agg, Col, Equals
    from engine.program.names import SUM

    _key, plain, _connected_key, connected = _connected()
    catalog = connected.catalog
    names = _names(catalog)
    country, amount = Col("t0", names.index(f"City{ARROW}country")), Col("t0", names.index("Amount"))
    said = unmatched(catalog, Agg(SUM, amount, "t0", (Equals(country, "France"),)))
    assert said == {"table": "orders", "column": "City", "entity": "city", "rows": 1, "of": 5, "names": ["Atlantis"],
                    "more": 0, "columns": [{"table": "orders", "column": "City", "entity": "city", "rows": 1, "of": 5}]}, said
    assert unmatched(catalog, Agg(SUM, amount, "t0")) is None, "a total of the sheet's own column leaves no line out"
    assert unmatched(plain.catalog, Agg(SUM, amount, "t0")) is None
    tier = Col("t0", names.index(f"Customer{ARROW}Tier"))
    assert unmatched(catalog, Agg(SUM, amount, "t0", (Equals(tier, "Gold"),))) is None, "a key's column is no place link"
    print("  PASS  an answer says which lines its link matched nothing on")


def test_a_place_column_few_cells_match_is_not_linked() -> None:
    few = PlaceLink("orders", "City", 1, "city", BRIDGE, True, 5, LINK_MIN_CELLS - 1)
    share = PlaceLink("orders", "City", 1, "city", BRIDGE, True, 40, 6)
    _key, plain, _ck, _c = _connected(links=_links(place=few, keys=(), money=()))
    assert links_on(plain.catalog, _links(place=few, keys=(), money=())) == []
    assert links_on(plain.catalog, _links(place=share, keys=(), money=())) == [], "production routes only on most of a column's cells"
    assert links_on(plain.catalog, _links(keys=(), money=())) == [Link("t0", 1, "City", "city", BRIDGE)]
    print("  PASS  a place column whose mapping holds few of its cells is not linked")


def test_a_place_column_of_one_value_is_linked() -> None:
    """The owner's entry list (2026-12-22): State is "VIC" on every line, production routes it to the states, and its
    link was dropped for holding fewer than three distinct cells, so "customers from US" found no country. A place
    column production routes is linked with fewer when its mapping holds every one of its distinct cells: a list of
    one state, or of two. Contrasts: one of two cells matched is not linked, nor two of three (a yes/no column was
    routed as cities by one of its cells, the demo's bank-marketing); an entity column of one matched cell is not (an
    entity's table is a sample of its class); a place column with no mapping rows is not."""
    one = PlaceLink("orders", "City", 1, "city", BRIDGE, True, 1, 1)
    _key, plain, _ck, _c = _connected(links=_links(place=one, keys=(), money=()))
    assert links_on(plain.catalog, _links(place=one, keys=(), money=())) == [Link("t0", 1, "City", "city", BRIDGE)]
    both = PlaceLink("orders", "City", 1, "city", BRIDGE, True, 2, 2)
    assert links_on(plain.catalog, _links(place=both, keys=(), money=())) == [Link("t0", 1, "City", "city", BRIDGE)]
    for cells, matched in ((2, 1), (3, 2)):
        chance = PlaceLink("orders", "City", 1, "city", BRIDGE, True, cells, matched)
        assert links_on(plain.catalog, _links(place=chance, keys=(), money=())) == [], (cells, matched)
    unbridged = PlaceLink("orders", "City", 1, "city", BRIDGE, False, 1, 1)
    assert links_on(plain.catalog, _links(place=unbridged, keys=(), money=())) == []
    bank = EntityLink("orders", "Customer", 0, "bank", "bank", BRIDGE, False, True, 1, True)
    assert links_on(plain.catalog, RequestLinks(columns={"orders": tuple(ORDERS["columns"])}, entities=(bank,))) == []
    print("  PASS  a place column of one value is linked")


def test_a_key_whose_values_repeat_adds_nothing() -> None:
    twice = {**CUSTOMERS, "rows": [*CUSTOMERS["rows"], ["Ann", "Bronze"]]}
    _key, _plain, _ck, connected = _connected(customers=twice)
    assert f"Customer{ARROW}Tier" not in _names(connected.catalog), "a join on a repeated key would repeat lines"
    assert f"City{ARROW}country" in _names(connected.catalog)
    print("  PASS  a key whose values repeat in the other table adds nothing")


def test_a_reached_column_that_restates_the_lines_own_column_is_not_added() -> None:
    """The fresh dev set served at aca45cf0: a key the Decisions API found between a sheet's tabs reached the other tab's
    columns, and "Statewide Rank → MS-DRG Description" stood beside the tab's own MS-DRG Description, "Line → County"
    beside its own County; the closed questions offered both, and the reading went to the reached one. A column a key or
    the knowledgebase reaches that, on every line it fills, holds the folded cell of a column the table already has adds
    no fact to the line, so it is not added: "City → country" beside the sheet's own Country (a line the mapping does
    not match is not compared), "Customer → City" beside the order's own City. One line that differs keeps it; a
    converted amount states its unit and stays, even at a rate of one."""
    _use_fake_reader()
    countries = ["FRANCE", "France", "Japan", "Japan", "Nowhere"]
    orders = {"name": "orders", "columns": [*ORDERS["columns"], "Country"],
              "rows": [[*row, country] for row, country in zip(ORDERS["rows"], countries)]}
    customers = {"name": "customers", "columns": ["Customer", "Tier", "City"],
                 "rows": [[*row, order[1]] for row, order in zip(CUSTOMERS["rows"], ORDERS["rows"])]}

    def connected_names(orders, customers, money=()):
        tables = normalize_tables([orders, customers])
        links = RequestLinks({"orders": tuple(orders["columns"]), "customers": tuple(customers["columns"])}, (PLACE,), (), (KEY,), money)
        with scratch_database() as database:
            _knowledgebase(database)
            key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
            _connected_key, connected = connected_workbook(key, plain, links, database.connection, "USD" if money else None)
        return _names(connected.catalog), connected.catalog

    names, catalog = connected_names(orders, customers)
    assert f"City{ARROW}country" not in names and f"Customer{ARROW}City" not in names, names
    assert f"City{ARROW}country{ARROW}continent" in names and f"Customer{ARROW}Tier" in names, names
    tier = names.index(f"Customer{ARROW}Tier")
    assert sorted(key for key in catalog.identities if key[0] == "t0") == [("t0", 0), ("t0", tier)], catalog.identities
    texts = catalog.table("t0").texts
    assert all(len(texts[position]) == len(texts[0]) for position in range(len(names))), "no cell of a column not added is left"
    assert texts[tier] == ["Gold", "Silver", "Gold", "Bronze", "Gold"], texts[tier]
    moved = {**orders, "rows": [*orders["rows"][:3], [*orders["rows"][3][:4], "China"], orders["rows"][4]]}
    elsewhere = {**customers, "rows": [*customers["rows"][:3], ["Di", "Bronze", "Kyoto"], customers["rows"][4]]}
    names, _catalog = connected_names(moved, elsewhere)
    assert f"City{ARROW}country" in names and f"Customer{ARROW}City" in names, names
    sheet = MoneyLink("orders", 3, None, (2,), ("rate_to_usd",), AS_OF, (("USD", (("EUR", "1"), ("JPY", "1"))),))
    names, catalog = connected_names(orders, customers, (sheet,))
    _, usd = _column(catalog, f"Amount{ARROW}USD")
    assert usd == [100.0, 50.0, 2000.0, 3000.0, 10.0], usd
    print("  PASS  a reached column that restates the line's own column is not added; one that differs on a line, and a conversion, are")


def test_a_reached_number_the_sheet_measures_itself_is_not_added() -> None:
    """Fresh dev at 2026-12-08: a Colorado permit sheet's area column reached the knowledgebase's population, and "area →
    population" stood beside the sheet's own totalPopulation; "jurisdictions over 50,000 residents" was read on the
    knowledgebase's figure (FD-0493, FD-0496), which the sheet's own answered without the links. A reached number the
    table measures in a number column of its own (its name holds the reached name's words, its numbers of the reached
    ones' order) is not added. A column of another order whose name holds the word, or one of the order under another
    name, measures something else, and the reached column stays."""
    _use_fake_reader()

    def connected_names(column, values):
        orders = {"name": "orders", "columns": [*ORDERS["columns"], column],
                  "rows": [[*row, value] for row, value in zip(ORDERS["rows"], values)]}
        tables = normalize_tables([orders, CUSTOMERS])
        links = RequestLinks({"orders": tuple(orders["columns"]), "customers": tuple(CUSTOMERS["columns"])}, (PLACE,))
        with scratch_database() as database:
            _knowledgebase(database)
            key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
            _connected_key, connected = connected_workbook(key, plain, links, database.connection, None)
        return _names(connected.catalog)

    reached = f"City{ARROW}population"
    own = ["2050000", "515000", "13900000", "2700000", "40"]           # the cities' own figures, of the reached ones' order
    names = connected_names("totalPopulation", own)
    assert reached not in names and f"City{ARROW}country" in names, names
    assert reached in connected_names("population growth %", ["0.4", "1.1", "0.2", "-0.3", "2"]), "another order: not its measure"
    assert reached in connected_names("Sales", own), "a name that does not hold the reached name measures something else"
    print("  PASS  a reached number the sheet measures in its own column is not added; another order or another name keeps it")


def test_a_reached_number_a_key_brings_that_the_sheet_measures_itself_is_not_added() -> None:
    """Fresh dev at 2026-12-08 (3b with the measure rule, served): Washington's April 1 population sheet keeps each
    jurisdiction's 2026 Population Estimate, and its Line column keys into another tab whose Jurisdiction reached the
    knowledgebase's population. The measure rule dropped "Jurisdiction → population" on the sheet itself, and the key
    brought it back as "Line → Jurisdiction → population", read for the average 2026 estimate of Benton County's cities
    (FD-0268: 3,935 where the sheet's own figures give 37,002). A number the other table reached in the knowledgebase is
    that measure through the key too: not added where the table measures it in its own column; the tab the key reads
    keeps it, the key's other columns stay, and under another name the key's figure stays."""
    _use_fake_reader()
    sites = {"name": "sites", "columns": ["Site", "City"],
             "rows": [["A", "Paris"], ["B", "Lyon"], ["C", "Tokyo"], ["D", "Osaka"], ["E", "Atlantis"]]}
    bridge = mapping_name("sites", "City", "city", "qid")

    def connected_names(column, values):
        counts = {"name": "counts", "columns": ["Site", "Visits", column],
                  "rows": [[site, str(10 * (i + 1)), value] for i, (site, value) in enumerate(zip("ABCDE", values))]}
        tables = normalize_tables([counts, sites])
        links = RequestLinks({"counts": tuple(counts["columns"]), "sites": tuple(sites["columns"])},
                             (PlaceLink("sites", "City", 1, "city", bridge, True, 5, 4),), (),
                             (KeyLink("counts", "Site", 0, "sites", "Site", 0),), ())
        with scratch_database() as database:
            _knowledgebase(database)
            assert database.replace_mapping("sites", "City", "city", "qid", MAPPING_KNOWLEDGEBASE,
                                            [("Paris", "city", "Q90", "France", "Q515", None, ""), ("Lyon", "city", "Q456", "France", "Q515", None, ""),
                                             ("Tokyo", "city", "Q1490", "Japan", "Q515", None, ""),
                                             ("Osaka", "city", "Q35765", "Japan", "Q515", None, "")]) == bridge
            key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
            _connected_key, connected = connected_workbook(key, plain, links, database.connection, None)
        return _names(connected.catalog, "t0"), _names(connected.catalog, "t1")

    reached = f"Site{ARROW}City{ARROW}population"
    own = ["2050000", "515000", "13900000", "2700000", "40"]           # the cities' own figures, of the reached ones' order
    counts, sites_names = connected_names("Population 2026", own)
    assert f"City{ARROW}population" in sites_names, sites_names
    assert reached not in counts and f"Site{ARROW}City{ARROW}country" in counts, counts
    assert reached in connected_names("Sales", own)[0], "a name that does not hold the reached name measures something else"
    print("  PASS  a reached number a key brings that the sheet measures in its own column is not added")


def test_a_link_on_another_column_at_that_place_is_not_placed() -> None:
    moved = RequestLinks({"orders": ("Customer", "Town", "Amount", "Currency"), "customers": tuple(CUSTOMERS["columns"])}, (PLACE,))
    _key, plain, _ck, _c = _connected()
    assert links_on(plain.catalog, moved) == []
    print("  PASS  a link whose column is another column of the compiled table is not placed")


def test_a_table_with_a_place_column_takes_no_entity_link() -> None:
    entity = EntityLink("orders", "Customer", 0, "bank", "bank", BRIDGE, False, True, 5, True)
    _key, plain, _ck, _c = _connected()
    placed = links_on(plain.catalog, _links(keys=(), money=(), entities=(entity,)))
    assert placed == [Link("t0", 1, "City", "city", BRIDGE)], placed
    alone = links_on(plain.catalog, _links(place=None, keys=(), money=(), entities=(entity,)))
    assert alone == [Link("t0", 0, "Customer", "bank", BRIDGE, "bank")], alone
    print("  PASS  a table with a place column takes no entity link")


# ------------------------------------------------------------------------------------------------------- negative
def test_without_links_the_workbook_is_its_own() -> None:
    _use_fake_reader()
    tables = _tables()
    with scratch_database() as database:
        key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
        assert database.links(key, tables) is None, "a database with no linker connects nothing"
        empty = RequestLinks({"orders": tuple(ORDERS["columns"])})
        assert connected_workbook(key, plain, empty, database.connection) == (key, plain)
    print("  PASS  without links the workbook is its own")


def test_the_preparation_is_kept_by_what_the_links_reach() -> None:
    _key, _plain, first, prepared = _connected()
    _key, _plain, again, kept = _connected()
    _key, _plain, other, _ = _connected(tokyo=14_000_000)
    _key, _plain, converted, _ = _connected("USD")
    assert first == again and kept is prepared, "two requests reaching the same rows share one preparation"
    assert other != first, "a request reaching other knowledgebase rows prepares its own"
    assert converted != first
    print("  PASS  the connected preparation is kept by what its links reach")


def test_a_workbook_near_the_cache_is_kept_with_its_connected_form() -> None:
    """A connected form holds more cells than its workbook, and the cache let go of one entry at a time: a workbook
    whose cells with its form's pass the cache's kept its form alone, so every later question read the workbook's
    stored record or prepared it again, and connected it again. DataBench test's 079_Coffee with a column of US states
    (2,385,872 cells, its form 2,982,320, a cache of 5,000,000): 170 s, 193 s, 154 s and 169 s for four questions
    through the served entry on the workstation (2026-12-22). A later question on the workbook prepares and connects
    nothing. Contrastive: another workbook read meanwhile lets the first go whole, and the first's next question
    prepares and connects it again."""
    import engine.prepared as prepared_module
    import engine.program.answer as answer
    import engine.program.connected as connected_module
    from unittest.mock import patch

    _use_fake_reader()
    tables = _tables()
    others = normalize_tables([{"name": "stock", "columns": ["Item", "Units"], "rows": [["Nut", "4"], ["Bolt", "9"]]}])
    done = {"prepared": 0, "connected": 0}
    prepare, connect = answer.prepare, connected_module.connect

    def prepared(workbook):
        done["prepared"] += 1
        return prepare(workbook)

    def connected(*args):
        done["connected"] += 1
        return connect(*args)

    def question():
        """One request on its own database: the workbook read, then connected, as TableQuery.workbook reads it."""
        with scratch_database() as database:
            _knowledgebase(database)
            key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
            return key, connected_workbook(key, plain, _links(), database.connection)[0]

    kept = prepared_module._WORKBOOKS
    with patch.dict(kept, clear=True):
        key, identity = question()
        own, form = kept[key][1], kept[identity][1]
    assert form > own, (own, form)
    with patch.dict(kept, clear=True), patch.object(prepared_module, "WORKBOOK_CACHE_CELLS", form), \
            patch.object(answer, "prepare", prepared), patch.object(connected_module, "connect", connected):
        assert question() == (key, identity) and done == {"prepared": 1, "connected": 1}, done
        assert list(kept) == [key, identity], "the workbook is let go for its connected form"
        question()
        question()
        assert done == {"prepared": 1, "connected": 1}, f"a later question prepares or connects the workbook again: {done}"
        other, _ = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(others))
        assert list(kept) == [other], "a workbook another pushes out goes with its connected form"
        question()
        assert done == {"prepared": 3, "connected": 2}, done      # the other workbook's preparation, then the first's again
    print("  PASS  a workbook near the cache is kept with its connected form")


# -------------------------------------------------------------------------------------------- through select_query
def test_select_query_reads_the_connected_workbook_and_asks_the_currency_first() -> None:
    _use_fake_reader()
    tables = _tables()
    states = []

    def rule(name, question, state):
        states.append((name, state))
        if name == "convert":
            return {_option(question, "USD"): 0.9}
        if name == "reading":
            return {next(option for option in question["criteria"] if option != NONE): 0.9}
        return {NONE: 0.9} if NONE in question["criteria"] else {}
    transport = FakeTransport(rule)
    import engine.prepared as prepared_module
    built = []
    held = prepared_module.connected_workbook

    def counted(*args, **kwargs):
        built.append(args[4] if len(args) > 4 else kwargs.get("target"))
        return held(*args, **kwargs)
    prepared_module.connected_workbook = counted
    try:
        with scratch_database() as database:
            _knowledgebase(database)
            database.link_with(lambda _tables: _links())
            planner = TableQuery.__new__(TableQuery)
            question = "total amount in US dollars by country"
            selection = _with_transport(transport, lambda: planner.select_query(question, tables))
            again = _with_transport(transport, lambda: planner.select_query(question, tables))
            assert current_database() is database
    finally:
        prepared_module.connected_workbook = held
    assert built == [None, "USD"], f"a request connects its workbook once per currency: {built}"
    assert again.pool == selection.pool
    assert selection.converts, "the convert question read the currency: the path's reading certifies a conversion"
    called = [name for name, _ in states]
    assert called.count("convert") == 1, "the convert question is asked once per request"
    assert called[0] == "convert", called
    headers = {column["header"] for name, state in states if name != "convert" for table in state.get("workbook", ())
               for column in table["columns"]}
    assert f"Amount{ARROW}USD" in headers and f"City{ARROW}country" in headers and f"Customer{ARROW}Tier" in headers, sorted(headers)
    convert_headers = {column["header"] for name, state in states if name == "convert" for table in state["workbook"] for column in table["columns"]}
    assert f"Amount{ARROW}USD" not in convert_headers and f"City{ARROW}country" in convert_headers
    assert selection.pool, "the connected workbook lists candidates"
    print("  PASS  select_query asks the currency first, once per request, and reads the connected workbook")


def test_the_spider_evaluator_connects_the_keys_serving_finds() -> None:
    """The Spider evaluator registers the request's own links as serving does (engine/prepared.py link_tables, whose
    table_links engine/knowledge_bridges.py request_links extends with the knowledgebase), so a key between two tables
    reaches the other table's columns; before, the evaluator registered no linker and read every database
    unconnected."""
    import inspect

    import spider.probe.full_eval as full_eval
    from engine.prepared import link_tables
    assert inspect.getsource(full_eval.predict).count("link_tables(database, enc, schema_fks)") == 1
    assert inspect.getsource(full_eval.ast_predict).count("link_tables(database, enc, schema_fks)") == 1
    with scratch_database() as database:
        link_tables(database, TableQuery(), None)
        tables = _tables()
        key, _prepared = prepared_workbook(tables)
        links = database.links(key, tables)
    assert links is not None, "the evaluator registers the request's links"
    assert links.keys == (KeyLink("orders", "Customer", 0, "customers", "Customer", 0,
                                  mapping_name("orders", "Customer", "customers", "Customer")),), links.keys
    assert not (links.places or links.entities or links.money), "Spider has no knowledgebase"
    assert links.columns == {"orders": tuple(ORDERS["columns"]), "customers": tuple(CUSTOMERS["columns"])}


def test_a_key_matched_by_its_format_joins_through_its_mapping() -> None:
    """A key whose cells equal the other table's only once their case and spaces are set aside (" ann", "BOB") is found
    (engine/relations.py discover_fks: ``mapped``), held as its mapping in the request's database (one table, listed in
    _mappings), and the connected workbook reads each line's tier through it. Before (2026-11-30) the key was not found
    and the orders reached no tier."""
    from engine.prepared import MAPPING_TABLE, link_tables

    orders = {"name": "orders", "columns": ["Customer", "City", "Amount", "Currency"],
              "rows": [[" ann", "Paris", "100", "EUR"], ["BOB", "Lyon", "50", "EUR"], ["cy ", "Tokyo", "2000", "JPY"],
                       ["Di", "Osaka", "3000", "JPY"], ["ann", "Paris", "10", "EUR"]]}
    _use_fake_reader()
    tables = normalize_tables([orders, CUSTOMERS])
    with scratch_database() as database:
        link_tables(database, TableQuery(), None)
        key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
        links = database.links(key, tables)
        mapping = mapping_name("orders", "Customer", "customers", "Customer")
        assert links.keys == (KeyLink("orders", "Customer", 0, "customers", "Customer", 0, mapping),), links.keys
        assert [row[0] for row in database.mappings("orders", MAPPING_TABLE)] == [mapping]
        held = dict(database.connection.execute(f'SELECT "value", "target" FROM main."{mapping}"').fetchall())
        assert held == {"ann": "Ann", "BOB": "Bob", "cy": "Cy", "Di": "Di"}, held
        _connected_key, connected = connected_workbook(key, plain, links, database.connection, None)
    tiers, _ = _column(connected.catalog, f"Customer{ARROW}Tier")
    assert tiers == ["Gold", "Silver", "Gold", "Bronze", "Gold"], tiers
    # Its trail's combined sheet shows each order's customer beside the customers' own key the mapping matched it to.
    from engine.program.language import Agg, Col, Equals
    from engine.program.names import COUNT

    tier = _names(connected.catalog).index(f"Customer{ARROW}Tier")
    combined = _trail_record(connected.catalog, Agg(COUNT, None, "t0", (Equals(Col("t0", tier), "gold"),)))["views"][0]
    headers, rows = _sheet(combined)
    assert headers[:3] == [("orders", "Customer"), ("customers", "Customer"), ("customers", "Tier")], headers
    # it reads both tables, named as the request names them: with no inputs the client named the step's sources by
    # the store tables its SQL reads (the outside review of U1, 2026-12-15)
    assert combined["inputs"] == ["orders", "customers"], combined["inputs"]
    assert [row[:3] for row in rows] == [["ann", "Ann", "Gold"], ["BOB", "Bob", "Silver"], ["cy", "Cy", "Gold"], ["Di", "Di", "Bronze"],
                                         ["ann", "Ann", "Gold"]], rows
    print("  PASS  a key matched by its format joins through its mapping, its combined sheet showing both keys")


def test_the_retry_reads_what_the_links_reach() -> None:
    """The retry (engine/retry.py) reads the workbook the Decisions path reads (engine/tables.py TableQuery.workbook):
    each compiled table with the columns the request's links add to it, so a retried question reads a city's continent
    and a customer's tier. Before (6d239ad1) it read the sheet's own columns alone and a Retry on "total amount in
    Europe" could only say the sheet holds no continent. Contrast: the unconnected workbook has no such column."""
    from engine.retry import retry, workbook_tables
    from tests.test_sql_ast import _neon

    _key, plain, _connected_key, connected = _connected()
    tables = {table["name"]: table for table in workbook_tables(connected.catalog)}
    orders = tables["orders"]
    continent = orders["columns"].index(f"City{ARROW}country{ARROW}continent")
    assert [row[continent] for row in orders["rows"]] == ["Europe", "Europe", "Asia", "Asia", None], orders["rows"]
    assert [row[orders["columns"].index("Amount")] for row in orders["rows"]] == [100.0, 50.0, 2000.0, 3000.0, 10.0]
    assert f"Customer{ARROW}Tier" in orders["columns"], orders["columns"]
    assert all(ARROW not in name for name in workbook_tables(plain.catalog)[0]["columns"])
    europe = f'SELECT SUM("Amount") AS "total amount" FROM "orders" WHERE "City{ARROW}country{ARROW}continent" = \'Europe\''
    prompts, restore = _neon([{"answerable": True, "sql": europe, "reason": "Adds Amount over the European cities."}])
    try:
        with scratch_database():
            retried = retry("total amount in Europe", list(tables.values()), TableQuery.guard.__get__(TableQuery.__new__(TableQuery)))
    finally:
        restore()
    assert retried.answered and retried.rows == ((150,),), retried
    assert f'"City{ARROW}country{ARROW}continent" TEXT values: \'Europe\', \'Asia\'' in prompts[0], prompts[0]
    print("  PASS  the retry reads what the request's links reach")


def test_a_decided_readings_trail_names_and_badges_what_it_reads() -> None:
    """A decided reading that takes a column the links reach is the answer, so its
    trail must show that column as the world routes' did (owner, 2026-12-09; docs/SHEETS_AS_REASONING.md rules 2, 5
    and 7): its stage over the store named as the request names it ("City → country", not c3_f), the knowledgebase's
    column badged as Wikidata's and an amount in another currency as the European Central Bank's, the upload's own as
    the upload's, folds in the sheet's spelling ("France", not "france") in its rows and in the label that filters on
    them, and the answer's figure on the wire as the number it is (150, not "150"). Until then every own-data trail
    showed `_t0__c3_f` badged as calculated and "where _role = 'record' and c3_f = 'france'"."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    from engine.deterministic import DeterministicAnalysis, ExecutionMode
    from engine.numeric import wire_rows
    from engine.prepared import SharedConnection
    from engine.program.execute import displayed, prepare
    from engine.program.language import Agg, Col, Equals
    from engine.program.lowering import to_plan
    from engine.program.names import SUM
    from engine.tables import StoreNames

    _key, _plain, _connected_key, connected = _connected("USD")
    catalog = connected.catalog
    names = _names(catalog)
    amount, city = names.index("Amount"), names.index("City")
    country, usd = names.index(f"City{ARROW}country"), names.index(f"Amount{ARROW}USD")
    program = Agg(SUM, Col("t0", amount), "t0", (Equals(Col("t0", country), "france"),))
    tables = RequestTables(catalog)
    prepare(program, tables)
    shared = SharedConnection(tables.connection)
    engine = create_engine("sqlite+pysqlite://", creator=lambda: shared, poolclass=StaticPool)

    def run(store_names):
        return DeterministicAnalysis(to_plan(program, catalog, "t"), conversation_schema="main", dataset_version="sheet",
                                     names=store_names).run(engine, mode=ExecutionMode.VERIFY, estimated_rows=5)
    result = run(StoreNames(catalog))
    record = result.record()
    stage = record["views"][0]
    shown = {record["column"]: record for record in stage["column_provenance"]}
    assert shown[f"City{ARROW}country"] == {"kind": "reference", "source": "Wikidata", "table": "orders",
                                             "column": f"City{ARROW}country", "operation": "knowledgebase lookup"}, shown
    assert shown["Amount"] == {"kind": "input", "source": "upload", "table": "orders", "column": "Amount"}, shown
    assert len(stage["column_provenance"]) == len(stage["columns"]), "a badge for every column, so the server keeps them"
    assert f"City{ARROW}country = 'France'" in stage["label"] and "c" + str(country) + "_f" not in stage["label"], stage["label"]
    spelled = stage["columns"].index(f"{sql_table('t0')}__c{country}_f")
    assert {row[spelled] for row in stage["rows"]} == {"France"}, stage["rows"]
    # both programs keep the store's names and folds: the label and rows are the display, the SQL is what ran
    assert f"c{country}_f" in stage["sql"] and "'france'" in stage["sql"]
    # the answer's figure: text every rule reads as before, a number on the wire
    figure = displayed(program, [tuple(row.values()) for row in result.rows], tables)
    assert figure == (("150",),) and wire_rows(figure) == [[150]], (figure, wire_rows(figure))
    store = StoreNames(catalog)
    assert store.provenance(sql_table("t0"), f"c{usd}_n")["source"] == "European Central Bank"
    assert store.provenance(sql_table("t0"), f"c{city}_f")["kind"] == "input"
    assert store.provenance(sql_table("t0"), "_role")["kind"] == "derived" and store.column(sql_table("t0"), "_role") == "line kind"
    assert store.provenance("orders", "City") is None, "a request table's own sheet is badged by the server as before"
    # Contrast: a run given no names (a world trail, an evaluator) shows the store as it is
    bare = run(None).record()["views"][0]
    assert "column_provenance" not in bare and "'france'" in bare["label"], bare["label"]
    print("  PASS  a decided reading's trail names and badges the store's columns; its figure is a number on the wire")


def _trail_record(catalog, program):
    """The record a decided reading's trail serves (engine/program/lowering.py trail, run as engine/tables.py
    _run_member runs it), on a fresh request database for ``catalog``."""
    return _trail_run(catalog, program)[0].record()


def _trail_run(catalog, program):
    """(the run of a decided reading's trail, the request's tables it ran on)."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    from engine.deterministic import DeterministicAnalysis, ExecutionMode
    from engine.prepared import SharedConnection
    from engine.program.execute import prepare
    from engine.program.lowering import trail
    from engine.tables import StoreNames

    tables = RequestTables(catalog)
    prepare(program, tables)
    plan = trail(program, catalog, tables, "t")
    shared = SharedConnection(tables.connection)
    engine = create_engine("sqlite+pysqlite://", creator=lambda: shared, poolclass=StaticPool)
    result = DeterministicAnalysis(plan, conversation_schema="main", dataset_version="sheet",
                                   names=StoreNames(catalog)).run(engine, mode=ExecutionMode.VERIFY, estimated_rows=5)
    with engine.connect() as connection:
        assert_one_query(result, connection)
    return result, tables


def _served_record(catalog, program):
    """A decided reading's record as serving leaves it (engine/tables.py _run_member): its trail run, and the Result
    overlaid with the answer's own columns and rows (engine/sql_rank.py PoolSelection.shown and columns)."""
    from engine.deterministic.service import overlay_result
    from engine.numeric import wire_rows
    from engine.program.execute import answered, displayed
    from engine.program.output import answer_columns

    result, tables = _trail_run(catalog, program)
    shown = result.output_rows()
    columns = list(shown[0]) if shown else []
    rows = answered(program, displayed(program, [tuple(row.get(column) for column in columns) for row in shown], tables), catalog)
    record = result.record()
    overlay_result(record, list(answer_columns(program, catalog)), wire_rows(rows))
    return record


def _sheet(view):
    """A sheet's (table chip, header) per column and its rows, as the workspace draws them (tests/test_datasets.py)."""
    from tests.test_datasets import _header

    provenance = view.get("column_provenance") or []
    return [_header(column, provenance[i] if i < len(provenance) else None) for i, column in enumerate(view["columns"])], view["rows"]


def test_a_decided_readings_trail_is_the_sheets_a_person_builds() -> None:
    """The owner, 2026-12-15, of production's trail for "total amount in France in US dollars": "what is this stupid
    line kind and rows? ... How do I know where 333.374 comes from? ... There is no lookup". Its one sheet was a filter
    of `_t0___role`, a fold, a converted amount and a row id. The trail is the sheets a person builds by hand
    (docs/SHEETS_AS_REASONING.md): the upload's own columns with city → country beside City (looked up, Wikidata's),
    each line's exchange rate and its day (the European Central Bank's), the lines kept by the person's condition
    alone, each amount times its rate, and their total; no store column on any sheet."""
    from tests.test_datasets import sheet_contract

    from engine.program.language import Agg, Col, Equals
    from engine.program.lowering import owed
    from engine.program.names import SUM

    _key, _plain, _connected_key, connected = _connected("USD")
    catalog = connected.catalog
    names = _names(catalog)
    country, usd = names.index(f"City{ARROW}country"), names.index(f"Amount{ARROW}USD")
    program = Agg(SUM, Col("t0", usd), "t0", (Equals(Col("t0", country), "france"),))
    record = _trail_record(catalog, program)
    views = record["views"]
    assert [view["op"] for view in views] == ["world_join", "world_join", "filter", "convert", "group_agg"], [view["op"] for view in views]
    lookup, rates, kept, calculated, total = views
    headers, rows = _sheet(lookup)
    assert headers == [("orders", "Customer"), ("orders", "City"), ("orders", f"City{ARROW}country"), ("orders", "Amount"),
                       ("orders", "Currency")], headers
    assert rows[0] == ["Ann", "Paris", "France", "100", "EUR"], rows
    assert lookup["inputs"] == ["orders"] and lookup["label"] == f"look up City{ARROW}country on City", (lookup["inputs"], lookup["label"])
    assert [p["source"] for p in lookup["column_provenance"]] == ["upload", "upload", "Wikidata", "upload", "upload"]
    headers, rows = _sheet(rates)
    # the rate is the European Central Bank's, no column of the orders: its chip is the sheet it was looked up on
    assert headers[-2:] == [("exchange rates", f"Amount{ARROW}USD rate"), ("exchange rates", f"Amount{ARROW}USD rate date")], headers
    # each rate beside the day the European Central Bank published it, not the day it was looked up on (Found 3,
    # 2026-12-17: production's trail dated a rate the 17th that the ECB published on the 16th)
    assert rows[2][-2:] == ["0.0067", PUBLISHED] and rows[4][-2:] == ["1.1", AS_OF], rows       # Tokyo in JPY; Atlantis's EUR
    assert kept["label"] == f"where City{ARROW}country = 'France'", kept["label"]
    headers, rows = _sheet(calculated)
    assert headers[-1] == ("orders", f"Amount{ARROW}USD"), headers
    assert [row[-1] for row in rows] == [110, 55] and [row[3] for row in rows] == ["100", "50"], rows
    assert total["rows"] == [[165]] and total["is_output"], total
    served = {"views": views, "result": {"rows": [[165]]}, "deterministic": {"owed": owed(program, catalog)}}
    assert sheet_contract(served, [ORDERS, CUSTOMERS]) == [], sheet_contract(served, [ORDERS, CUSTOMERS])
    print("  PASS  a decided reading's trail: the upload's columns, the lookup, the rates, the kept lines, amount × rate")


def test_a_row_label_or_position_is_a_real_filter_even_on_an_all_record_sheet() -> None:
    """The transfer demo selected the Toronto row by label. The answer said 8 over six visible lines totaling 61."""
    from engine.program.language import Agg, Col, Contains, OnLine, Taken
    from engine.program.names import LAST, SUM

    _use_fake_reader()
    hospitals = ["Mayo Clinic", "Massachusetts General Hospital", "Johns Hopkins Hospital",
                 "Cleveland Clinic", "Charite", "Toronto General Hospital"]
    rows = [[hospital, f"2026-08-{day:02d}", str(value)] for hospital, day, value in
            zip(hospitals, [4, 6, 8, 11, 13, 15], [14, 11, 9, 12, 7, 8])]
    tables = normalize_tables([{"name": "transfers", "columns": ["hospital", "signed", "transfers"], "rows": rows}])
    _, prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
    for selection, label, kept, total in (
        ({"where": (OnLine("t0", "toronto general hospital 2026-08-15"),)}, "Toronto General Hospital 2026-08-15", 1, 8),
        ({"taken": Taken(LAST, 2)}, "row position >= 5", 2, 15),
        ({"where": (Contains(Col("t0", 0), "toronto"),)}, "hospital contains 'toronto'", 1, 8),
        ({}, None, 6, 61),
    ):
        program = Agg(SUM, Col("t0", 2), "t0", **selection)
        views = _trail_record(prepared.catalog, program)["views"]
        assert views[-1]["rows"] == [[total]], views
        if label is None:
            assert [v["op"] for v in views] == ["group_agg"], views
            continue
        assert [v["op"] for v in views] == ["filter", "group_agg"], views
        filtered, output = views
        assert filtered["inputs"] == ["transfers"] and output["inputs"] == [filtered["name"]], views
        assert filtered["rows"] == rows[-kept:] and filtered["lines"] == kept, filtered
        assert label in filtered["label"] and "_label" not in filtered["label"] and "_line" not in filtered["label"], filtered
    print("  PASS  row labels and positions keep their filters, and an unfiltered total adds no step")


def test_the_few_highest_numbers_a_figure_takes_are_one_filter_in_the_sheets_words() -> None:
    """"What is the total of the three highest age values" was answered with a list of the three lines (the generated
    sweep, 2026-12-23). A figure of the few highest or lowest numbers of a column keeps its lines by one filter at the
    last number taken, and where two lines hold that number and one is left out, at it as far as the row position of the
    last taken: the filter sheet lists the lines taken and reads in the upload's words, the figure sheet adds them, and
    the sheet contract holds. Contrast: with no tie at the cut the filter is the number alone."""
    from engine.program.language import Agg, Col, Taken
    from engine.program.lowering import owed
    from engine.program.names import HIGHEST, LOWEST, SUM
    from tests.test_datasets import sheet_contract

    _use_fake_reader()
    hospitals = ["Mayo Clinic", "Massachusetts General Hospital", "Johns Hopkins Hospital", "Cleveland Clinic", "Charite", "Toronto General Hospital"]
    rows = [[hospital, f"2026-08-{day:02d}", str(value)] for hospital, day, value in zip(hospitals, [4, 6, 8, 11, 13, 15], [14, 11, 9, 12, 9, 8])]
    upload = {"name": "transfers", "columns": ["hospital", "signed", "transfers"], "rows": rows}
    _, prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(normalize_tables([upload])))
    for taken, label, kept, total in (
            (Taken(HIGHEST, 4), "where (transfers > 9 or (transfers = 9 and row position <= 3))", [0, 1, 2, 3], 46),     # 14 12 11 and Johns Hopkins's 9, not Charite's
            (Taken(LOWEST, 2), "where (transfers < 9 or (transfers = 9 and row position <= 3))", [2, 5], 17),            # Toronto's 8 and Johns Hopkins's 9
            (Taken(HIGHEST, 3), "where transfers >= 11", [0, 1, 3], 37)):
        program = Agg(SUM, Col("t0", 2), "t0", taken=taken)
        views = _trail_record(prepared.catalog, program)["views"]
        assert [view["op"] for view in views] == ["filter", "group_agg"], views
        filtered, output = views
        assert filtered["label"] == label and filtered["rows"] == [rows[at] for at in kept] and output["rows"] == [[total]], (taken, filtered["label"], filtered["rows"], output["rows"])
        served = {"views": views, "result": {"rows": [[total]]}, "deterministic": {"owed": owed(program, prepared.catalog)}}
        assert sheet_contract(served, [upload]) == [], sheet_contract(served, [upload])
    print("  PASS  the few highest or lowest numbers a figure takes are one filter in the sheet's words")


def test_the_few_lines_another_columns_values_take_are_one_filter_in_the_sheets_words() -> None:
    """"What is the average trip distance of the ten most recent trips according to tpep pickup datetime" was answered
    with the plain average (the generated sweep over DataBench's training tables, 2026-12-23). A figure of the few lines
    with another column's highest or latest values keeps them by one filter at the last value taken: where lines tie at
    it and one is left out, at it as far as the row position of the last taken, and in a column of times, whose times
    the store does not hold, the lines of that day taken each by its row position. The filter sheet lists the lines
    taken and reads in the upload's words, the figure sheet adds or averages them, and the sheet contract holds.
    Contrast: with no tie at the cut the filter is the day alone."""
    from engine.program.language import Agg, Col, Taken
    from engine.program.lowering import owed
    from engine.program.names import AVG, HIGHEST, LOWEST, SUM
    from tests.test_datasets import sheet_contract

    _use_fake_reader()
    rows = [["a", "2026-01-09", "2023-01-07 08:59:26", "1"], ["b", "2026-01-09", "2023-01-07 08:59:03", "2"],
            ["c", "2026-01-09", "2023-01-07 08:59:16", "4"], ["d", "2026-01-05", "2023-01-06 23:59:59", "8"]]
    upload = {"name": "trips", "columns": ["Trip", "Day", "Pickup", "Distance"], "rows": rows}
    _, prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(normalize_tables([upload])))
    day, pickup = Col("t0", 1), Col("t0", 2)
    for function, taken, label, kept, figure in (
            (AVG, Taken(HIGHEST, 2, day), "where (Day > 2026-01-09 or (Day = 2026-01-09 and row position <= 2))", ["a", "b"], 1.5),     # a and b of the three on Jan 9
            (AVG, Taken(HIGHEST, 2, pickup), "where (Pickup > 2023-01-07 or (Pickup = 2023-01-07 and (row position = 1 or row position = 3)))", ["a", "c"], 2.5),     # 08:59:26, 08:59:16
            (AVG, Taken(LOWEST, 2, pickup), "where (Pickup < 2023-01-07 or (Pickup = 2023-01-07 and row position = 2))", ["b", "d"], 5.0),     # Jan 6, then 08:59:03
            (SUM, Taken(HIGHEST, 3, day), "where Day >= 2026-01-09", ["a", "b", "c"], 7)):
        program = Agg(function, Col("t0", 3), "t0", taken=taken)
        views = _trail_record(prepared.catalog, program)["views"]
        assert [view["op"] for view in views] == ["filter", "group_agg"], views
        filtered, output = views
        assert filtered["label"] == label and [row[0] for row in filtered["rows"]] == kept and output["rows"] == [[figure]], (taken, filtered["label"], filtered["rows"], output["rows"])
        served = {"views": views, "result": {"rows": [[figure]]}, "deterministic": {"owed": owed(program, prepared.catalog)}}
        assert sheet_contract(served, [upload]) == [], sheet_contract(served, [upload])
    print("  PASS  the few lines another column's values take are one filter in the sheet's words")


def test_served_rank_and_output_boundaries() -> None:
    """Damage the actual overlay, with both its Result and its last sheet changed to match."""
    from copy import deepcopy
    from unittest.mock import patch

    from engine.deterministic import service
    from engine.program.language import Breakdown, Col, Rank
    from engine.program.lowering import owed
    from engine.program.names import AVG, ENTITY_GROUP, SUM
    from engine.program.output import answer_columns
    from tests.test_datasets import sheet_contract

    catalog = _connected("USD")[-1].catalog
    tables = [ORDERS, CUSTOMERS]
    country = Col("t0", _names(catalog).index(f"City{ARROW}country"))
    amount = Col("t0", _names(catalog).index(f"Amount{ARROW}USD"))

    def served(program):
        record = _trail_record(catalog, program)
        columns = list(answer_columns(program, catalog))
        rows = deepcopy(record["views"][-1]["rows"])
        service.overlay_result(record, columns, rows)
        answer = {"views": record["views"], "result": {"columns": columns, "rows": rows},
                  "deterministic": {"owed": owed(program, catalog)}}
        assert not sheet_contract(answer, tables), sheet_contract(answer, tables)
        return answer

    for function in (SUM, AVG):
        answer = served(Rank(ENTITY_GROUP, "t0", measure=amount, key=country, function=function))
        last = answer["views"][-1]
        assert last["rows"][0][0] == "France"
        low = next(row for row in answer["views"][-2]["rows"] if row[0] == "Japan")
        last["rows"] = answer["result"]["rows"] = [deepcopy(low)]
        assert any("order puts first" in e for e in sheet_contract(answer, tables)), sheet_contract(answer, tables)

    answer = served(Breakdown(SUM, amount, "t0", (country,)))
    extra = deepcopy(answer)
    extra["views"].insert(1, dict(extra["views"][0], name="unused_lookup"))
    assert any("no path to the Result" in e for e in sheet_contract(extra, tables))
    for view in answer["views"][-2:]:
        view["rows"][1] = deepcopy(view["rows"][0])
    answer["result"]["rows"] = deepcopy(answer["views"][-1]["rows"])
    assert any("group keys" in e for e in sheet_contract(answer, tables)), sheet_contract(answer, tables)

    rows = [[str(i)] for i in range(120)]
    source = {"name": "customers", "columns": ["Customer"], "rows": rows}
    full = {"name": "last", "logical_name": "listing", "inputs": ["customers"], "columns": ["Customer"],
            "rows": rows, "lines": 120, "is_output": True, "op": "select"}
    answer = {"views": [deepcopy(full)], "result": {"rows": deepcopy(rows), "columns": ["Customer"]},
              "deterministic": {"owed": {"stages": [], "combined": []}}}
    with patch.object(service, "RECORD_LINES", 10 ** 9):
        assert not sheet_contract(answer, [source]), sheet_contract(answer, [source])
        answer["result"]["rows"][50][0] = "wrong"
        assert sheet_contract(answer, [source])
        answer["result"]["rows"] = deepcopy(rows)
    with patch.object(service, "RECORD_LINES", 50):
        answer["views"][0]["rows"] = rows[:50]
        assert not sheet_contract(answer, [source]), sheet_contract(answer, [source])
        answer["result"]["rows"] = rows[:50]
        assert sheet_contract(answer, [source])
    print("  PASS  served group ranks, duplicate groups and full and preview Result lengths")


def test_the_returned_workbook_still_matches_the_execution() -> None:
    from copy import deepcopy

    from engine.deterministic import service
    from engine.program.language import Agg, Col, Equals, Rank
    from engine.program.lowering import owed
    from engine.program.names import ENTITY_GROUP, SUM
    from engine.program.output import answer_columns
    from tests.test_datasets import observe_execution, sheet_contract

    catalog = _connected("USD")[-1].catalog
    tables = [ORDERS, CUSTOMERS]

    def served(program):
        record = _trail_record(catalog, program)
        record["owed"] = owed(program, catalog)
        columns = list(answer_columns(program, catalog))
        rows = deepcopy(record["views"][-1]["rows"])
        with observe_execution() as evidence:
            service.overlay_result(record, columns, rows)
        reply = {"views": record.pop("views"), "result": {"columns": columns, "rows": rows}, "deterministic": record}
        assert not sheet_contract(reply, tables, evidence=evidence)
        return reply, evidence

    reply, evidence = served(Agg(SUM, Col("t0", 2), "t0", (Equals(Col("t0", 0), "ann"),)))
    damaged = deepcopy(reply)
    removed = damaged["views"].pop(0)
    damaged["views"][-1]["inputs"] = removed["inputs"]
    damaged["views"][-1]["rows"] = damaged["result"]["rows"] = [[5160]]
    damaged["deterministic"]["kept_whole"] = [
        {"stage": "filtered", "reads": ["orders"], "label": "where Amount >= 0", "lines": 5}]
    assert any("filters kept whole differ" in e for e in sheet_contract(damaged, tables, evidence=evidence))
    for field in ("columns", "rows"):
        damaged = deepcopy(reply)
        del damaged["result"][field]
        assert sheet_contract(damaged, tables, evidence=evidence)
    damaged = deepcopy(reply)
    damaged["views"][-1]["columns"] = damaged["result"]["columns"] = ["total Quantity"]
    assert any("selected answer" in e for e in sheet_contract(damaged, tables, evidence=evidence))

    country = Col("t0", _names(catalog).index(ARROW.join(["City", "country"])))
    amount = Col("t0", _names(catalog).index(ARROW.join(["Amount", "USD"])))
    reply, evidence = served(Rank(ENTITY_GROUP, "t0", measure=amount, key=country, function=SUM))
    # A correct total and final Result do not excuse a different operation, unit or source on the way.
    for field, value in (("computes", "lowest"), ("section_label", "Discounts")):
        damaged = deepcopy(reply)
        damaged["views"][-2][field] = value
        assert any(field + " differs" in e for e in sheet_contract(damaged, tables, evidence=evidence))
    damaged = deepcopy(reply)
    damaged["views"][-2]["columns"][-1] = "total Amount GBP"
    assert any("displayed headings" in e for e in sheet_contract(damaged, tables, evidence=evidence))
    damaged = deepcopy(reply)
    damaged["views"][-2]["column_provenance"][-1]["source"] = "Wrong source"
    assert any("column source" in e for e in sheet_contract(damaged, tables, evidence=evidence))
    for order in ([], [dict(reply["views"][-1]["order"][0], descending=False)]):
        damaged = deepcopy(reply)
        damaged["views"][-1]["order"] = order
        damaged["result"]["rows"] = damaged["views"][-1]["rows"] = [["Japan", 33.5]]
        assert any("order differs" in e for e in sheet_contract(damaged, tables, evidence=evidence))
    source = {"name": "customers", "columns": ["Customer"], "rows": [[str(i)] for i in range(120)]}
    rows = source["rows"]
    output = {"name": "last", "logical_name": "listing", "inputs": ["customers"], "columns": ["Customer"],
              "rows": rows[:50], "lines": 120, "is_output": True, "op": "select"}
    record = {"views": [deepcopy(output)], "owed": {"stages": [], "combined": []}}
    with observe_execution() as evidence:
        service.overlay_result(record, ["Customer"], rows)
    answer = {"views": record.pop("views"), "result": {"columns": ["Customer"], "rows": deepcopy(rows)}, "deterministic": record}
    assert not sheet_contract(answer, [source], evidence=evidence)
    answer["result"]["rows"][50] = ["changed after overlay"]
    assert any("Result rows differ" in e for e in sheet_contract(answer, [source], evidence=evidence))
    print("  PASS  returned workbook matches the separate pre-overlay execution")


def test_a_retried_answer_shows_the_rows_its_own_query_returns() -> None:
    """The eleventh outside review (2026-12-17): the dataset suite's checker passed every retried answer unread (its
    sheets, its execution and its backend each exempt), and a synthetic "SELECT 42" shown as 999 passed. A retried
    answer is the retry's one written query (engine/retry.py), so it carries that query, and the rows it shows are the
    rows the query returns on the copies the retry read: the suite's observer runs each retry query again where it ran."""
    from copy import deepcopy
    from unittest.mock import patch

    import engine.retry as retry_module
    from engine.llm import WrittenQuery
    from engine.tables import retried_check, retried_result
    from tests.test_datasets import observe_execution, sheet_contract

    question = "total amount of the orders"

    def retried(*sqls):
        """The retry of the question, its writer answering each of ``sqls`` in turn, as served, and its evidence."""
        written = [WrittenQuery(True, sql, "the total amount", 0, 0) for sql in sqls]
        with observe_execution() as evidence, patch.object(retry_module, "write_query", side_effect=written):
            done = retry_module.retry(question, [ORDERS], lambda sql: (True, "ok"))
        assert done.answered and not done.error, done
        return {"question": question, "sql": done.sql, "result": retried_result(done), "check": retried_check(done)}, evidence

    answer, evidence = retried('SELECT SUM("Amount") AS total FROM "orders"')
    assert answer["result"]["rows"] == [[sum(float(row[2]) for row in ORDERS["rows"])]], answer["result"]
    assert sheet_contract(answer, [ORDERS], evidence=evidence) == [], sheet_contract(answer, [ORDERS], evidence=evidence)
    # damaged: the rows shown are not the query's
    shown = deepcopy(answer)
    shown["result"]["rows"] = [[999]]
    assert any("not the rows its query returns" in message for message in sheet_contract(shown, [ORDERS], evidence=evidence))
    # damaged: the review's case, a query never run on the workbook shown with rows of its own
    other = dict(deepcopy(answer), sql="SELECT 42", result={"columns": ["42"], "rows": [[999]]})
    assert any("was not run" in message for message in sheet_contract(other, [ORDERS], evidence=evidence))
    # damaged: a retried answer with rows and no query
    bare = dict(deepcopy(answer), sql=None)
    assert any("carries no query" in message for message in sheet_contract(bare, [ORDERS], evidence=evidence))
    # a repaired query: the one that ran last is the answer's, and its rows are checked
    answer, evidence = retried('SELECT nothing FROM "orders"', 'SELECT COUNT(*) AS n FROM "orders"')
    assert answer["result"]["rows"] == [[len(ORDERS["rows"])]] and not sheet_contract(answer, [ORDERS], evidence=evidence)
    # negative: the retry's word that the sheet cannot answer shows no rows and owes none
    cannot = {"question": question, "sql": None, "result": None, "clarify": True,
              "check": {"state": "retried", "level": None, "answerable": False}}
    assert sheet_contract(cannot, [ORDERS], evidence=evidence) == []
    print("  PASS  a retried answer shows the rows its own query returns on the copies it read")


def test_a_replys_query_defines_every_step_it_reads() -> None:
    """A chat completion ends with the one query that computed it (orchestrator/openai_api.py whole_query). A step that
    keeps every line has no sheet since 2026-12-15, and the reply built its query from the sheets' steps: "What is the
    total amount?" replied `SELECT decimal_sum(...) FROM "query_filtered"`, a step it defined nowhere (2026-12-26). The
    query is the engine's own now, with that step in it, and asked alone of the request's tables it gives the answer."""
    from engine.program.language import Agg, Col, Compare, Equals
    from engine.program.names import GE, SUM
    from orchestrator.openai_api import whole_query

    catalog = _connected("USD")[-1].catalog
    whole, anns = (sum(float(row[2]) for row in ORDERS["rows"] if keep(row[0])) for keep in (lambda name: True, lambda name: name.casefold() == "ann"))
    for kept, total in (((), whole), ((Compare(Col("t0", 2), GE, 0),), whole), ((Equals(Col("t0", 0), "ann"),), anns)):
        result, tables = _trail_run(catalog, Agg(SUM, Col("t0", 2), "t0", kept))
        record = result.record()
        query = whole_query({"status": "answered", "sql": record["final_sql"], "views": record["views"], "deterministic": {"sql": record["sql"]}})
        steps = [name for name in result.emission.sql.manifest["views"] if f'"{name}"' in query]
        assert steps and all(f'"{name}" AS (' in query for name in steps), query
        [[figure]] = tables.connection.execute(query).fetchall()
        assert float(figure) == total, (kept, figure, query)


def test_each_condition_a_reading_states_is_a_filtered_sheet_or_kept_whole() -> None:
    """The run's record declares the conditions a reading keeps lines by (engine/program/lowering.py owed ``filters``)
    and each filter of one that kept every line, with its condition (engine/deterministic/service.py ``kept_whole``).
    The fifth outside review (2026-12-15) left Ann's filter out of her total, re-pointed the total at the orders and
    changed it and the Result together to the orders' 5,160: every rule on the views passed. It dropped the record of
    what the total computes and served 999: passed, "not made". It headed a total of 165 "average" on the sheet and
    the Result together: passed. Each now fails; a condition that keeps every line still shows no sheet (rule 4), and
    its record is held against every line it read. Two of the review's cases stay out, each needing a truth the answer
    does not carry: a rate's day changed on every sheet together (the knowledgebase's, tests.test_geo), and line 51 of
    a Result the record cuts at 50 (the served suite carries every line)."""
    from copy import deepcopy

    from engine.deterministic import service
    from engine.program.language import Agg, Col, Compare, Equals
    from engine.program.lowering import owed
    from engine.program.names import GE, SUM
    from engine.program.output import answer_columns
    from tests.test_datasets import sheet_contract

    catalog = _connected("USD")[-1].catalog
    tables = [ORDERS, CUSTOMERS]

    def served(program):
        record = _trail_record(catalog, program)
        columns = list(answer_columns(program, catalog))
        rows = deepcopy(record["views"][-1]["rows"])
        service.overlay_result(record, columns, rows)
        return {"views": record["views"], "result": {"columns": columns, "rows": rows},
                "deterministic": {"owed": owed(program, catalog), "kept_whole": record["kept_whole"]}}

    def broken(answer, words):
        found = sheet_contract(answer, tables)
        assert any(words in line for line in found), f"{words!r} not among {found}"

    answer = served(Agg(SUM, Col("t0", 2), "t0", (Equals(Col("t0", 0), "ann"),)))
    assert answer["deterministic"]["owed"]["filters"] == 1 and answer["deterministic"]["kept_whole"] == [], answer["deterministic"]
    assert sheet_contract(answer, tables) == [], sheet_contract(answer, tables)
    lost = deepcopy(answer)
    filtered = next(view for view in lost["views"] if view["op"] == "filter")
    lost["views"].remove(filtered)
    lost["views"][-1]["inputs"] = list(filtered["inputs"])
    lost["views"][-1]["rows"] = lost["result"]["rows"] = [[sum(int(row[2]) for row in ORDERS["rows"])]]
    broken(lost, "keeps lines by 1 conditions; 0 filtered sheets")
    forged = deepcopy(lost)
    forged["deterministic"]["kept_whole"] = [{"stage": "filtered", "reads": ["orders"], "label": filtered["label"], "lines": 5}]
    broken(forged, "does not meet")

    every = served(Agg(SUM, Col("t0", 2), "t0", (Compare(Col("t0", 2), GE, 0),)))
    assert not any(view["op"] == "filter" for view in every["views"]), every["views"]
    [kept] = every["deterministic"]["kept_whole"]
    assert kept["reads"] == ["orders"] and kept["lines"] == 5 and "Amount" in kept["label"], kept
    assert sheet_contract(every, tables) == [], sheet_contract(every, tables)
    for change, words in ((dict(lines=4), "4 of its 5"), (dict(label=None), "its condition not recorded"),
                          (dict(reads=["t_nowhere"]), "which no sheet shows")):
        damaged = deepcopy(every)
        damaged["deterministic"]["kept_whole"][0].update(change)
        broken(damaged, words)
    damaged = deepcopy(every)
    damaged["deterministic"]["kept_whole"] = []
    broken(damaged, "keeps lines by 1 conditions")

    total = served(Agg(SUM, Col("t0", 2), "t0"))
    output = total["views"][-1]
    assert output["sheet_columns"] == ["SUM(Amount)"] and output["columns"] != output["sheet_columns"], output
    assert sheet_contract(total, tables) == [], sheet_contract(total, tables)
    unrecorded = deepcopy(total)
    del unrecorded["views"][-1]["sheet_columns"]
    unrecorded["views"][-1]["rows"] = unrecorded["result"]["rows"] = [[999]]
    broken(unrecorded, "no record of what")
    misheaded = deepcopy(total)
    misheaded["views"][-1]["columns"] = misheaded["result"]["columns"] = ["average Amount"]
    broken(misheaded, "'average Amount' heads 'SUM(Amount)'")
    for change, words in ((lambda a: a["result"].update(rows=[]), "the Result holds 0 lines"),
                          (lambda a: a["views"][-1]["rows"].append([8888]), "shows 2 lines where it holds 1"),
                          (lambda a: a["result"].update(columns=["total in GBP"]), "the Result headings differ"),
                          (lambda a: a["views"][-1].pop("is_output"), "exactly one output sheet, found 0"),
                          (lambda a: a.update(result={}), "the Result has no rows field"),
                          (lambda a: a.update(views=[]), "an answer with a Result shows no sheet")):
        damaged = deepcopy(total)
        change(damaged)
        broken(damaged, words)
    print("  PASS  each condition a reading states is a filtered sheet or kept whole by its condition; a figure is headed by what it computes")


def test_the_sheet_contract_rejects_a_trail_broken_each_way() -> None:
    """The outside review of U1 (2026-12-15) broke a right trail nine ways and tests/test_datasets.py sheet_contract
    let each pass: a step left out (the lookup, the rates, the calculation), the total alone, no sheet, a sheet naming
    no input, a rate dated 1900 or on a Sunday, an empty Result, an output sheet with a row the Result lacks. The Accuracy review
    (2026-12-15) broke it thirteen more ways the contract let pass, every one a sheet that is not its step recomputed
    from the sheet it reads: no record of the run, a filter keeping a Japan line or dropping a French one, a lookup
    dropping a line or reading Lyon's country as Japan, a rate of 1.2 with its product, a total of 999, Ann renamed,
    an amount changed on every derived sheet, a label saying Japan over French lines, a line the calculated sheet
    gains, the rate badged as the upload's; then a top results sheet showing the lowest line and a sorted sheet
    reversed. Each is caught, the cells a lookup reached and each rate against the request database's own mapping and
    knowledgebase rows (RequestTruth); the trail itself breaks nothing."""
    from contextlib import ExitStack
    from copy import deepcopy

    from tests.test_datasets import RequestTruth, sheet_contract

    from engine.program.language import Agg, Col, Equals
    from engine.program.lowering import owed
    from engine.program.names import AVG, COUNT, SUM

    _key, _plain, _connected_key, connected = _connected("USD")
    names = _names(connected.catalog)
    country, usd = names.index(f"City{ARROW}country"), names.index(f"Amount{ARROW}USD")
    program = Agg(SUM, Col("t0", usd), "t0", (Equals(Col("t0", country), "france"),))
    views = _trail_record(connected.catalog, program)["views"]
    intact = {"views": views, "result": {"rows": [[165]]}, "deterministic": {"owed": owed(program, connected.catalog)}}
    assert intact["deterministic"]["owed"] == {"stages": ["lookup", "rates", "calculated"], "combined": [], "filters": 1}, intact["deterministic"]
    with ExitStack() as stack:
        database = stack.enter_context(scratch_database())
        _knowledgebase(database)
        truth = RequestTruth(database)

        def contract(response):
            return sheet_contract(response, [ORDERS, CUSTOMERS], truth)

        assert contract(intact) == [], contract(intact)

        def broken(change, response=intact):
            response = deepcopy(response)
            change(response)
            return contract(response)

        def by(response, step):
            return next(view for view in response["views"] if view["logical_name"] == step)

        def leave_out(*steps):
            """The trail without ``steps``, each reader of a step left out re-pointed at what that step read: no sheet
            then reads one that is not shown."""
            def change(response):
                for step in steps:
                    gone = by(response, step)
                    response["views"].remove(gone)
                    for view in response["views"]:
                        view["inputs"] = [read for name in view["inputs"] for read in (gone["inputs"] if name == gone["name"] else [name])]
            return change

        def each(*steps):
            """A change to each line of ``steps``' sheets: change(row) for every row."""
            def apply(change):
                def damage(response):
                    for step in steps:
                        for row in by(response, step)["rows"]:
                            change(row)
                return damage
            return apply

        def drop_line(step, at, *, counted):
            """Line ``at`` of ``step`` left out, its line count left as it was or (``counted``) lowered with it."""
            def damage(response):
                view = by(response, step)
                view["rows"].pop(at)
                if counted:
                    view["lines"] = len(view["rows"])
            return damage

        def several(*changes):
            def damage(response):
                for change in changes:
                    change(response)
            return damage

        def ann(column, value):
            return lambda row: row.__setitem__(column, value) if row[0] == "Ann" else None

        def lyon_in_japan(row):
            if row[1] == "Lyon":
                row[2] = "Japan"

        def total(value):
            def damage(response):
                by(response, "total")["rows"][0][0] = value
                response["result"]["rows"] = [[value]]
            return damage

        def badged_as_upload(response):
            for badge in by(response, "rates")["column_provenance"]:
                if badge and badge.get("source") == "European Central Bank":
                    badge.update(kind="input", source="upload")
        tokyo_kept = lambda response: by(response, "filtered")["rows"].append(deepcopy(by(response, "rates")["rows"][2]))
        ways = {"no lookup": leave_out("lookup"), "no rates": leave_out("rates"), "no calculation": leave_out("calculated"),
                "the total alone": leave_out("lookup", "rates", "filtered", "calculated"),
                "no sheet owed declared": lambda response: response.update(deterministic={}),
                "no sheet": lambda response: response.update(views=[]),
                "no input named": lambda response: response["views"][0].update(inputs=[]),
                "a rate dated 1900": lambda response: response["views"][-2]["rows"][0].__setitem__(-2, "1900-01-01"),
                # on every sheet alike, and the knowledgebase holds Ann's 1.1 on that Sunday too, carried from Friday: only
                # the day tells it, the ECB publishing none on a Sunday (Found 3: formesign-contracts' trail showed Sundays)
                "a rate dated a Sunday": each("rates", "filtered", "calculated")(ann(6, SUNDAY)),
                "an empty Result": lambda response: response["result"].update(rows=[]),
                "a row the Result lacks": lambda response: response["views"][-1]["rows"].append(["8888"]),
                # the Accuracy review's thirteen
                "no record, no lookup": several(lambda response: response.pop("deterministic"), leave_out("lookup")),
                "no record, the total alone": several(lambda response: response.pop("deterministic"),
                                                      leave_out("lookup", "rates", "filtered", "calculated")),
                "the filter keeps a Japan line": tokyo_kept,
                "the filter keeps a Japan line, counted": several(tokyo_kept, lambda response: by(response, "filtered").update(lines=3)),
                "the filter drops a French line": several(drop_line("filtered", 1, counted=False), drop_line("calculated", 1, counted=False)),
                "the filter drops a French line, counted": several(drop_line("filtered", 1, counted=True), drop_line("calculated", 1, counted=True),
                                                                   total(110)),
                "the lookup drops a line": drop_line("lookup", 4, counted=False),
                "the lookup drops a line, counted": drop_line("lookup", 4, counted=True),
                "Lyon's country is Japan": each("lookup", "rates", "filtered", "calculated")(lyon_in_japan),
                "Ann's rate is 1.2 with its product": several(each("rates", "filtered")(ann(5, "1.2")),
                                                              each("calculated")(ann(5, "1.2")), each("calculated")(ann(7, 120))),
                "a total of 999": total(999),
                "Ann is Zed on the calculated sheet": each("calculated")(lambda row: row.__setitem__(0, "Zed") if row[0] == "Ann" else None),
                "Ann's amount is 200 on every derived sheet": several(each("lookup", "rates", "filtered", "calculated")(ann(3, "200")),
                                                                      each("calculated")(ann(7, 220)), total(275)),
                "the label says Japan": lambda response: by(response, "filtered").update(label=f"where City{ARROW}country = 'Japan'"),
                "the calculated sheet gains a line": lambda response: by(response, "calculated")["rows"].append(
                    ["Cy", "Tokyo", "Japan", "2000", "JPY", "0.0067", PUBLISHED, "13.4"]),
                "the rate badged as the upload's": badged_as_upload}
        passed = [way for way, change in ways.items() if not broken(change)]
        assert not passed, f"the contract let a broken trail pass: {passed}"
        # On a trail with no filter only the request's database can tell a wrong lookup or rate: Lyon in Japan on every
        # sheet, or Ann's euros at 1.2 with every figure after it agreeing.
        average = Agg(AVG, Col("t0", usd), "t0", ())
        plain = _trail_record(connected.catalog, average)["views"]
        whole = {"views": plain, "result": {"rows": deepcopy(plain[-1]["rows"])}, "deterministic": {"owed": owed(average, connected.catalog)}}
        assert contract(whole) == [], contract(whole)
        moved = deepcopy(whole)
        for view in moved["views"]:
            if view["logical_name"] in ("rates", "calculated"):
                for row in view["rows"]:
                    if row[0] == "Ann":
                        row[4] = "1.2"
                        if view["logical_name"] == "calculated":
                            row[-1] = 120
        moved["views"][-1]["rows"] = moved["result"]["rows"] = [["43.9"]]
        assert any("the knowledgebase holds 1.1" in line for line in contract(moved)), contract(moved)
        assert not any("knowledgebase" in line for line in sheet_contract(moved, [ORDERS, CUSTOMERS])), "a rate was checked with no database"
        country_trail = _trail_record(connected.catalog, Agg(COUNT, None, "t0", (Equals(Col("t0", country), "france"),)))["views"]
        lookup = next(view for view in country_trail if view["logical_name"] == "lookup")
        for row in lookup["rows"]:
            if row[1] == "Lyon":
                row[2] = "Japan"
        assert any("'Lyon' reaches 'Japan' where the knowledgebase holds 'France'" in line
                   for line in contract({"views": [lookup], "deterministic": {"owed": {"stages": ["lookup"], "combined": []}}})), lookup
        # The trail production served for this question before the sheets came back (5294ce14: a filter and the total,
        # tests/data/served_trail_without_its_sheets.json) is refused for the sheets it owed and left out.
        served = json.loads((Path(__file__).parent / "data" / "served_trail_without_its_sheets.json").read_text(encoding="utf-8"))
        refused = contract({**intact, "views": served["views"]})
        missing = [f"the reading owes a {stage} sheet; none is shown" for stage in ("lookup", "rates", "calculated")]
        assert all(line in refused for line in missing), refused
    # A key's combined sheet reads both tables; one that reads the upload alone hides where Tier came from.
    _key, _plain, _connected_key, keyed = _connected()
    tier = _names(keyed.catalog).index(f"Customer{ARROW}Tier")
    program = Agg(COUNT, None, "t0", (Equals(Col("t0", tier), "gold"),))
    combined = {"views": _trail_record(keyed.catalog, program)["views"], "deterministic": {"owed": owed(program, keyed.catalog)}}
    combined["result"] = {"rows": deepcopy(combined["views"][-1]["rows"])}
    assert combined["deterministic"]["owed"] == {"stages": [], "combined": ["customers"], "filters": 1}, combined["deterministic"]
    assert sheet_contract(combined, [ORDERS, CUSTOMERS]) == [], sheet_contract(combined, [ORDERS, CUSTOMERS])
    tiers = deepcopy(combined)
    tiers["views"][0]["rows"][1][2] = "Gold"
    assert sheet_contract(tiers, [ORDERS, CUSTOMERS]), "a combined sheet giving Bob a tier customers does not hold passed"
    combined["views"][0]["inputs"] = ["orders"]
    assert sheet_contract(combined, [ORDERS, CUSTOMERS]), "a combined sheet that reads one table passed"
    # The Accuracy review's second round: an ordering recomputed from the sheet it reads, by the terms the record states
    # in that sheet's headers (engine/deterministic/service.py _orders). A top results sheet showing Ed's 11, the
    # lowest, under the highest, and a breakdown sorted the other way, passed every rule before.
    from engine.program.language import Breakdown, Rank
    from engine.program.names import ENTITY_LINE, HIGHEST
    ordered = 0
    for program, damage, because in (
            (Rank(ENTITY_LINE, "t0", HIGHEST, (), Col("t0", usd), (Col("t0", 0),)),
             lambda views: views[-1].update(rows=[["Ed", 11]]), "not the lines its order puts first"),
            (Breakdown(SUM, Col("t0", usd), "t0", (Col("t0", country),)),
             lambda views: views[-1].update(rows=views[-1]["rows"][::-1]), "against its order")):
        views = _trail_record(connected.catalog, program)["views"]
        assert [term["by"] for term in views[-1]["order"] if not term["line"]], views[-1]
        right = {"views": views, "result": {"rows": deepcopy(views[-1]["rows"])}, "deterministic": {"owed": owed(program, connected.catalog)}}
        assert sheet_contract(right, [ORDERS, CUSTOMERS]) == [], sheet_contract(right, [ORDERS, CUSTOMERS])
        damaged = deepcopy(right)
        damage(damaged["views"])
        damaged["result"]["rows"] = deepcopy(damaged["views"][-1]["rows"])
        assert any(because in line for line in sheet_contract(damaged, [ORDERS, CUSTOMERS])), sheet_contract(damaged, [ORDERS, CUSTOMERS])
        ordered += 1
    print(f"  PASS  the sheet contract rejects a trail broken each of {len(ways) + 4 + ordered} ways and the trail served before, the trail itself breaking nothing")


def test_a_trail_shows_what_a_key_holds_as_both_tables_combined() -> None:
    """A column a key holds from another request table is that table's: the trail's first sheet combines the two
    tables, each column under its own table ("customers", "Tier"), and a filter on it follows; a condition on a line's
    role alone, which keeps every line of a table of records, is no sheet (rule 3)."""
    from engine.program.language import Agg, Col, Equals
    from engine.program.names import COUNT

    _key, _plain, _connected_key, connected = _connected()
    catalog = connected.catalog
    tier = _names(catalog).index(f"Customer{ARROW}Tier")
    views = _trail_record(catalog, Agg(COUNT, None, "t0", (Equals(Col("t0", tier), "gold"),)))["views"]
    assert [view["op"] for view in views] == ["join", "filter", "group_agg"], [view["op"] for view in views]
    headers, rows = _sheet(views[0])
    assert headers == [("orders", "Customer"), ("customers", "Customer"), ("customers", "Tier"), ("orders", "City"), ("orders", "Amount"),
                       ("orders", "Currency")], headers
    assert [row[:3] for row in rows[:2]] == [["Ann", "Ann", "Gold"], ["Bob", "Bob", "Silver"]], rows
    assert views[1]["label"] == "where Tier = 'Gold'" and len(views[1]["rows"]) == 3, views[1]
    assert views[2]["rows"] == [[3]], views[2]
    plain = _trail_record(catalog, Agg(COUNT, None, "t0", ()))["views"]
    assert [view["op"] for view in plain] == ["group_agg"], [view["op"] for view in plain]
    print("  PASS  a key's columns show as both tables combined; a role filter that keeps every line is no sheet")


def test_a_filter_on_a_converted_amount_reads_the_calculated_sheet() -> None:
    """A filter on an amount in the target currency reads the calculated sheet's column, so the calculated sheet
    comes first (its rates looked up before it), and the filter names the column as the request does."""
    from engine.program.language import Agg, Col, Compare
    from engine.program.names import COUNT, GT

    _key, _plain, _connected_key, connected = _connected("USD")
    catalog = connected.catalog
    usd = _names(catalog).index(f"Amount{ARROW}USD")
    views = _trail_record(catalog, Agg(COUNT, None, "t0", (Compare(Col("t0", usd), GT, 50.0),)))["views"]
    assert [view["op"] for view in views] == ["world_join", "convert", "filter", "group_agg"], [view["op"] for view in views]
    assert views[2]["label"] == f"where Amount{ARROW}USD > 50", views[2]["label"]
    assert views[3]["rows"] == [[2]], views[3]       # Ann's 110 and Bob's 55; Cy's 13.4, Di's 20.1 and Ed's 11 are not
    print("  PASS  a filter on a converted amount follows the calculated sheet")


def test_a_filter_sheet_is_shown_only_where_it_drops_lines_and_says_empty_in_words() -> None:
    """docs/SHEETS_AS_REASONING.md row 4: a filtered sheet appears when lines are dropped. The outside review of U1
    (2026-12-15) found a filter that drops none shown as a sheet repeating the one before it, and a blank check
    labelled "IS NOT NULL". Atlantis has no country: "City → country is not empty" drops its line and is a sheet so
    labelled; every line names its customer: "Customer is not empty" drops none and is no sheet, its count the same."""
    from engine.program.language import Agg, Col, IsBlank
    from engine.program.names import COUNT

    _key, _plain, _connected_key, connected = _connected()
    catalog = connected.catalog
    country = _names(catalog).index(f"City{ARROW}country")
    views = _trail_record(catalog, Agg(COUNT, None, "t0", (IsBlank(Col("t0", country), filled=True),)))["views"]
    assert [view["op"] for view in views] == ["world_join", "filter", "group_agg"], [view["op"] for view in views]
    assert views[1]["label"] == f"where City{ARROW}country is not empty", views[1]["label"]
    assert len(views[1]["rows"]) == 4 and views[2]["rows"] == [[4]], views
    views = _trail_record(catalog, Agg(COUNT, None, "t0", (IsBlank(Col("t0", 0), filled=True),)))["views"]
    assert [view["op"] for view in views] == ["group_agg"], [(view["op"], view.get("label")) for view in views]
    assert views[0]["rows"] == [[5]], views
    print("  PASS  a filter sheet is shown only where it drops lines, a blank check said in words")


def test_a_grouping_sheet_is_named_and_headed_by_what_it_shows() -> None:
    """The outside review of U1 (2026-12-15) found an average labelled "total", its figure headed `value`, and a
    breakdown's sheet showing `rank_1`, each group's first line, which only orders the groups (and named the step
    "lowest" on the client, by that MIN). A grouping sheet is named by the function of the figures it shows and heads
    each figure by its formula; a figure of a line's own column is not shown. Contrast: a count, which reads no column,
    is "number of lines"; a listing of each distinct customer computes no figure and is "each Customer once"."""
    from engine.program.language import Agg, Breakdown, Col, Show
    from engine.program.lowering import owed
    from engine.program.names import AVG, COUNT, SUM

    _key, _plain, _connected_key, connected = _connected()
    catalog = connected.catalog

    def grouping(program):
        views = _trail_record(catalog, program)["views"]
        return next(view for view in views if view["op"] == "group_agg")
    by_customer = grouping(Breakdown(SUM, Col("t0", 2), "t0", (Col("t0", 0),)))
    assert by_customer["label"] == by_customer["computes"] == "total", by_customer
    assert by_customer["columns"] == ["Customer", "SUM(Amount)"] and all(len(row) == 2 for row in by_customer["rows"]), by_customer
    average = grouping(Agg(AVG, Col("t0", 2), "t0"))
    assert (average["label"], average["computes"], average["columns"]) == ("average", "average", ["AVERAGE(Amount)"]), average
    count = grouping(Breakdown(COUNT, None, "t0", (Col("t0", 1),)))
    assert (count["computes"], count["columns"]) == ("count", ["City", "number of lines"]), count
    listing = [view for view in _trail_record(catalog, Show("t0", (Col("t0", 0),), listing=True))["views"] if view["op"] == "group_agg"]
    assert listing and all(view["computes"] == "each Customer once" for view in listing), listing
    # a converted amount, computed on the calculated sheet, is headed by its name: a listing showed `key_1` and a
    # breakdown "SUM(Amount * Amount → USD rate)"
    from tests.test_datasets import sheet_contract
    _key, _plain, _converting_key, converting = _connected("USD")
    usd = Col("t0", _names(converting.catalog).index(f"Amount{ARROW}USD"))
    for program, heads in ((Show("t0", (Col("t0", 1), usd), listing=True), ["City", f"Amount{ARROW}USD"]),
                           (Breakdown(SUM, usd, "t0", (Col("t0", 1),)), ["City", f"SUM(Amount{ARROW}USD)"])):
        views = _trail_record(converting.catalog, program)["views"]
        grouped = next(view for view in views if view["op"] == "group_agg")
        assert grouped["columns"] == heads, grouped["columns"]
        served = {"views": views, "deterministic": {"owed": owed(program, converting.catalog)}}
        assert sheet_contract(served, [ORDERS, CUSTOMERS]) == [], sheet_contract(served, [ORDERS, CUSTOMERS])
    print("  PASS  a grouping sheet is named and headed by what it shows, never `value`, `rank_1` or `key_1`")


def test_a_total_by_month_heads_its_month_by_what_it_computes() -> None:
    """The dataset suite on U1a (2026-12-15): "how many orders per month?" grouped complex-promotions' orders by the
    year-month of order_date, and its total's sheet headed the month `key_0`. The Result renamed it "month of
    order_date", and nothing recorded what the column computes, so the contract could not recompute the total (a decided
    reading's missing record fails). A key a grouping computes from a column is headed by what it computes in the
    request's words, "month of Date" (it read the plan's function, year_month(Date), until the census of the program
    forms, 2026-12-16), and each total and the groups' order are recomputed from the days the upload holds. Contrast: a
    key that is a column is headed by the column; a total by year is "year of Date"."""
    from engine.program.language import Breakdown, Col
    from engine.program.lowering import owed
    from engine.program.names import COUNT, GRAIN_MONTH, GRAIN_YEAR, SUM
    from tests.test_datasets import sheet_contract

    dated = {"name": "orders", "columns": ["Customer", "Date", "Amount", "Currency"],
             "rows": [["Ann", "2026-01-05", "100", "EUR"], ["Bob", "2026-02-03", "50", "EUR"], ["Cy", "2026-01-20", "2000", "JPY"],
                      ["Di", "2025-03-01", "3000", "JPY"], ["Ed", "2026-02-14", "10", "EUR"]]}
    _use_fake_reader()
    _key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(normalize_tables([dated, CUSTOMERS])))
    catalog = plain.catalog
    for program, heads, rows in (
            (Breakdown(COUNT, None, "t0", (Col("t0", 1),), grain=GRAIN_MONTH), ["month of Date", "number of lines"],
             [["2026-01", 2], ["2026-02", 2], ["2025-03", 1]]),
            (Breakdown(SUM, Col("t0", 2), "t0", (Col("t0", 1),), grain=GRAIN_YEAR), ["year of Date", "SUM(Amount)"],
             [[2026, 2160], [2025, 3000]]),
            (Breakdown(COUNT, None, "t0", (Col("t0", 0),)), ["Customer", "number of lines"], None)):
        views = _trail_record(catalog, program)["views"]
        total = next(view for view in views if view["op"] == "group_agg")
        assert total["columns"] == heads, total["columns"]
        if rows is not None:
            assert sorted(total["rows"]) == sorted(rows), total["rows"]
        served = {"views": views, "deterministic": {"owed": owed(program, catalog)}}
        assert sheet_contract(served, [dated, CUSTOMERS]) == [], sheet_contract(served, [dated, CUSTOMERS])
    # the observed reason: the month headed by the plan's name, which nothing records
    monthly = Breakdown(COUNT, None, "t0", (Col("t0", 1),), grain=GRAIN_MONTH)
    views = _trail_record(catalog, monthly)["views"]
    for view in views:
        view["columns"] = ["key_0" if column == "month of Date" else column for column in view["columns"]]
    broken = sheet_contract({"views": views, "deterministic": {"owed": owed(monthly, catalog)}}, [dated, CUSTOMERS])
    assert any("no record of what 'key_0' computes" in line for line in broken), broken
    # a total that misstates a month's count is caught: the check recomputes from the days
    views = _trail_record(catalog, monthly)["views"]
    next(view for view in views if view["op"] == "group_agg")["rows"][0][1] = 3
    broken = sheet_contract({"views": views, "deterministic": {"owed": owed(monthly, catalog)}}, [dated, CUSTOMERS])
    assert any("number of lines reads 3" in line for line in broken), broken
    print("  PASS  a total by month heads its month \"month of Date\", and the contract recomputes it from the days")


def test_a_number_condition_reads_is_a_number_not_is_not_empty() -> None:
    """The Accuracy review (2026-12-15, live on 826a32e7): a condition that a cell is a number (IsNumber, which the
    decoder offers for number columns) is lowered as the column's number reading IS NOT NULL, and the label read every
    IS NOT NULL as "is not empty": IsNumber(City) kept none of a filled column's lines under "where City is not empty".
    A number column holding "n/a" is the real shape: its filtered sheet reads "where Amount is a number", keeps the
    four lines that hold one, and the total reads it. Contrast: a blank test of a text column still reads "is not
    empty". Negative: the old label over the same lines, and the "n/a" line kept under the new one, both fail."""
    from copy import deepcopy

    from engine.program.language import Agg, Col, IsBlank, IsNumber
    from engine.program.lowering import owed
    from engine.program.names import COUNT, SUM
    from tests.test_datasets import sheet_contract

    stray = {"name": "orders", "columns": ["Customer", "City", "Amount", "Currency"],
             "rows": [["Ann", "Paris", "100", "EUR"], ["Bob", "Lyon", "n/a", "EUR"], ["Cy", "Tokyo", "2000", "JPY"],
                      ["Di", "Osaka", "3000", "JPY"], ["Ed", "Paris", "10", "EUR"]]}
    _use_fake_reader()
    _key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(normalize_tables([stray, CUSTOMERS])))
    catalog = plain.catalog
    amount, customer = Col("t0", 2), Col("t0", 0)

    def trail(program):
        views = _trail_record(catalog, program)["views"]
        return {"views": views, "deterministic": {"owed": owed(program, catalog)}}

    for program, label, lines, figure in ((Agg(SUM, amount, "t0", (IsNumber(amount),)), "where Amount is a number", 4, 5110),
                                          (Agg(COUNT, None, "t0", (IsNumber(amount),)), "where Amount is a number", 4, 4)):
        served = trail(program)
        filtered = [view for view in served["views"] if view["op"] == "filter"]
        assert [view["label"] for view in filtered] == [label], [view["label"] for view in filtered]
        assert filtered[0]["lines"] == lines and all(row[0] != "Bob" for row in filtered[0]["rows"]), filtered[0]
        total = next(view for view in served["views"] if view["op"] == "group_agg")
        assert total["inputs"] == [filtered[0]["name"]] and total["rows"][0][0] == figure, total
        assert sheet_contract(served, [stray, CUSTOMERS]) == [], sheet_contract(served, [stray, CUSTOMERS])
    # a total of the column alone skips the "n/a" line as SUM does; whatever its trail shows, it says so in words
    served = trail(Agg(SUM, amount, "t0"))
    assert next(view for view in served["views"] if view["op"] == "group_agg")["rows"][0][0] == 5110
    assert not any("empty" in str(view.get("label")) for view in served["views"]), [v.get("label") for v in served["views"]]
    assert sheet_contract(served, [stray, CUSTOMERS]) == [], sheet_contract(served, [stray, CUSTOMERS])
    # contrast: a blank test of a text column is a test of emptiness
    served = trail(Agg(COUNT, None, "t0", (IsBlank(customer, filled=True), IsNumber(amount))))
    assert [view["label"] for view in served["views"] if view["op"] == "filter"] == \
        ["where Customer is not empty and Amount is a number"], [view.get("label") for view in served["views"]]
    # the observed reason: the same four lines under "is not empty" leave out Bob's filled "n/a"
    served = trail(Agg(SUM, amount, "t0", (IsNumber(amount),)))
    damaged = deepcopy(served)
    next(view for view in damaged["views"] if view["op"] == "filter")["label"] = "where Amount is not empty"
    assert any("leaves out" in line for line in sheet_contract(damaged, [stray, CUSTOMERS])), sheet_contract(damaged, [stray, CUSTOMERS])
    # and a sheet that keeps the "n/a" line under "is a number" holds a line its label refuses
    damaged = deepcopy(served)
    filtered = next(view for view in damaged["views"] if view["op"] == "filter")
    filtered["rows"].insert(1, ["Bob", "Lyon", "n/a", "EUR"])
    filtered["lines"] += 1
    assert sheet_contract(damaged, [stray, CUSTOMERS]), "a line that is no number passed under 'is a number'"
    print("  PASS  a number condition reads 'is a number' and keeps the lines that hold one; 'is not empty' is refused")


def test_a_second_sheet_of_one_step_is_numbered_never_named_by_its_table_id() -> None:
    """The Chrome gate on U1a (2026-12-16, live since 94eb71a6): orders-tiers' "total amount in France in US dollars
    after customer tier discount" showed a tab "t0 calculated". The trail's calculated sheet (each amount × its rate)
    met the question's own calculated sheet (the discount), and the trail named the second by the store's table id,
    which the tab shows with its underscores as spaces. Its stage is numbered instead, in the order of the tabs: the
    conversion's sheet, first, is "calculated" and the question's own after it "calculated 2" (the Accuracy review of
    U1a.1 found them numbered the other way). The contract refuses a table id in a stage's name or its label, and
    numbers against the tabs' order. Contrast: a trail whose name is free keeps "calculated"; a column of the upload
    named like a table id is the person's own word."""
    import re
    from copy import deepcopy

    from engine.program.language import Agg, Col, RowArithmetic
    from engine.program.lowering import owed
    from engine.program.names import MINUS, SUM
    from tests.test_datasets import sheet_contract

    _key, _plain, _connected_key, connected = _connected("USD")
    catalog = connected.catalog
    usd = _names(catalog).index(f"Amount{ARROW}USD")
    for program, stages in ((Agg(SUM, RowArithmetic(Col("t0", usd), MINUS, Col("t0", 2)), "t0"), ["calculated", "calculated_2"]),
                            (Agg(SUM, Col("t0", usd), "t0"), ["calculated"])):
        views = _trail_record(catalog, program)["views"]
        logical = [view["logical_name"] for view in views]
        assert [name for name in logical if name.startswith("calculated")] == stages, logical
        if len(stages) == 2:     # the first, the conversion's, multiplies each amount by its rate; the second reads it
            first, second = (next(view for view in views if view["logical_name"] == stage) for stage in stages)
            assert first["op"] == "convert" and first["name"] in second["inputs"], (first, second)
            numbered = views
        assert not any(re.search(r"(^|\s)t\d+(\s|$)", str(view["label"])) for view in views), [view["label"] for view in views]
        served = {"views": views, "deterministic": {"owed": owed(program, catalog)}}
        assert sheet_contract(served, [ORDERS, CUSTOMERS]) == [], sheet_contract(served, [ORDERS, CUSTOMERS])
    # the observed reason: the stage named by the table's id, as 94eb71a6 named it
    damaged = deepcopy(served)
    next(view for view in damaged["views"] if view["logical_name"] == "calculated")["logical_name"] = "t0_calculated"
    assert any("names a store table: 't0_calculated'" in line for line in sheet_contract(damaged, [ORDERS, CUSTOMERS])), \
        sheet_contract(damaged, [ORDERS, CUSTOMERS])
    # the order the Accuracy review found: the first sheet numbered "calculated 2", the one after it "calculated"
    swapped = deepcopy({"views": numbered, "deterministic": {"owed": owed(program, catalog)}})
    for view in swapped["views"]:
        view["logical_name"] = {"calculated": "calculated_2", "calculated_2": "calculated"}.get(view["logical_name"], view["logical_name"])
    assert any("numbered against the order of their tabs: ['calculated_2', 'calculated']" in line
               for line in sheet_contract(swapped, [ORDERS, CUSTOMERS])), sheet_contract(swapped, [ORDERS, CUSTOMERS])
    # a tab the client draws from the label: "t0 calculated" under a stage named "calculated"
    labelled = deepcopy(served)
    next(view for view in labelled["views"] if view["logical_name"] == "calculated")["label"] = "t0 calculated"
    assert any("names a store table: 't0 calculated'" in line for line in sheet_contract(labelled, [ORDERS, CUSTOMERS])), \
        sheet_contract(labelled, [ORDERS, CUSTOMERS])
    # contrast: an upload's own column "T1" in a label is the person's word
    own = deepcopy(served)
    next(view for view in own["views"] if view["logical_name"] == "calculated")["label"] = "where T1 above 3"
    tables = [{**ORDERS, "columns": [*ORDERS["columns"][:-1], "T1"]}, CUSTOMERS]
    assert not any("names a store table" in line for line in sheet_contract(own, tables)), sheet_contract(own, tables)
    # the Accuracy review of U1a.2, finding 6: a side's id and an id glued to a word are refused too, and a cell "t0"
    # anywhere in the upload no longer lets a tab "t0 calculated" pass; a quoted value the label reads is the person's
    stored = deepcopy(served)
    for label in ("t_1 calculated", "t_0 calculated", "t0calculated", "calculated (T2)"):
        next(view for view in stored["views"] if view["logical_name"] == "calculated")["label"] = label
        assert any(f"names a store table: {label!r}" in line for line in sheet_contract(stored, [ORDERS, CUSTOMERS])), \
            (label, sheet_contract(stored, [ORDERS, CUSTOMERS]))
    celled = [{**ORDERS, "rows": [*ORDERS["rows"][:-1], ["Ed", "Atlantis", "10", "t0"]]}, CUSTOMERS]
    next(view for view in stored["views"] if view["logical_name"] == "calculated")["label"] = "t0 calculated"
    assert any("names a store table: 't0 calculated'" in line for line in sheet_contract(stored, celled)), sheet_contract(stored, celled)
    next(view for view in stored["views"] if view["logical_name"] == "calculated")["label"] = "where Currency = 't0'"
    assert not any("names a store table" in line for line in sheet_contract(stored, celled)), sheet_contract(stored, celled)
    # a group with no bare name, numbered or not in order, is refused: "calculated_2", "calculated_3"
    for mapping in ({"calculated": "calculated_2", "calculated_2": "calculated_3"}, {"calculated": "calculated_3"}):
        renamed = deepcopy({"views": numbered, "deterministic": {"owed": owed(program, catalog)}})
        for view in renamed["views"]:
            view["logical_name"] = mapping.get(view["logical_name"], view["logical_name"])
        assert any("numbered against the order of their tabs" in line for line in sheet_contract(renamed, [ORDERS, CUSTOMERS])), \
            (mapping, sheet_contract(renamed, [ORDERS, CUSTOMERS]))
    # the Accuracy review of 40f606bb, finding 2: only the trail's own stages are numbered so; an absence's "absent_1",
    # an anchor's "anchored_1" and a merge's own id ("growth_2024", "top_5", "step_1") are names, never refused
    for name in ("absent_1", "anchored_1", "growth_2024", "top_5", "step_1"):
        renamed = deepcopy(served)
        renamed["views"][-1]["logical_name"] = name
        assert not any("numbered against" in line for line in sheet_contract(renamed, [ORDERS, CUSTOMERS])), \
            (name, sheet_contract(renamed, [ORDERS, CUSTOMERS]))
    # finding 3: a value the label compares is the person's, a cell "t_1" or the question's own "t7" that no cell holds;
    # an id the label compares nothing with is not, quoted or beside a compared value
    for label, refused in (("where Code = 't_1'", False), ("where Code = 't7'", False), ("where (Code = 't0' or Code = 't7')", False),
                           ("where Code in ('t0', 't7')", False), ("t0 where Currency = 't0'", True), ("'t0' calculated", True),
                           ("where Tier = 'Gold' on t0", True), ("'t_1' calculated", True)):
        next(view for view in stored["views"] if view["logical_name"] == "calculated")["label"] = label
        complaints = [line for line in sheet_contract(stored, celled) if "names a store table" in line]
        assert bool(complaints) == refused, (label, complaints)
    print("  PASS  a second sheet of one step is numbered in the tabs' order ('calculated', then 'calculated 2'), never named by the store's table id")


def test_an_amount_a_key_reaches_is_converted_on_the_sheets_and_its_table_shown_whole() -> None:
    """F4 of the Accuracy review of U1a.1, on production's link builder (opt1/f4_served.py, live knowledgebase): orders
    keyed to customers, each table with its own currency column. "Total credit amount in US dollars of the customers of
    orders in France" showed customer → credit amount → USD on a lookup sheet, with no rate, no rate's day and no
    product, and the reading owed a lookup alone, so the contract passed it; and every combined sheet left out the
    customers' Currency, which restates each order's own (connect's _restates), so the catalog held no copy of it. The
    amount a key reaches is now converted on the rates and calculated sheets at its line's rate, and the customers'
    own column is shown beside their key, by their name. Contrast: the orders' own conversion reads as before."""
    from engine.program.language import Agg, Col, Equals
    from engine.program.lowering import owed
    from engine.program.names import SUM
    from tests.test_datasets import _header, sheet_contract

    credited = {"name": "customers", "columns": ["Customer", "Tier", "Credit", "Cur"],
                "rows": [["Ann", "Gold", "500", "EUR"], ["Bob", "Silver", "200", "EUR"], ["Cy", "Gold", "90000", "JPY"],
                         ["Di", "Bronze", "10000", "JPY"], ["Ed", "Gold", "50", "EUR"]]}
    links = RequestLinks({"orders": tuple(ORDERS["columns"]), "customers": tuple(credited["columns"])}, (PLACE,), (), (KEY,),
                         (MONEY, MoneyLink("customers", 3, None, (2,), ("rate_to_gbp", "rate_to_usd"), AS_OF)))
    _key, _plain, _connected_key, connected = _connected("USD", customers=credited, links=links)
    catalog = connected.catalog
    names = _names(catalog)
    country = Col("t0", names.index(f"City{ARROW}country"))
    for column, stages, rates in ((f"Customer{ARROW}Credit{ARROW}USD", ["lookup", "rates", "calculated"], "look up the exchange rate to USD on Cur"),
                                  (f"Amount{ARROW}USD", ["lookup", "rates", "calculated"], "look up the exchange rate to USD on Currency")):
        program = Agg(SUM, Col("t0", names.index(column)), "t0", (Equals(country, "france"),))
        views = _trail_record(catalog, program)["views"]
        record = {"views": views, "deterministic": {"owed": owed(program, catalog)}}
        assert sorted(record["deterministic"]["owed"]["stages"]) == sorted(stages), record["deterministic"]["owed"]
        assert sheet_contract(record, [ORDERS, credited]) == [], sheet_contract(record, [ORDERS, credited])
        by_stage = {view["logical_name"]: view for view in views}
        assert by_stage["calculated"]["op"] == "convert" and by_stage["rates"]["label"] == rates, (by_stage["calculated"]["op"], by_stage["rates"]["label"])
        if column.startswith("Customer"):        # the orders' own conversion reads no key: no combined sheet
            combined = by_stage["combined"]
            provenance = combined.get("column_provenance") or []
            heads = [":".join(_header(name, provenance[at] if at < len(provenance) else None)) for at, name in enumerate(combined["columns"])]
            assert heads.count("customers:Cur") == 1 and heads.count("customers:Credit") == 1, heads
        else:
            assert "combined" not in by_stage, list(by_stage)
        # each line's amount times its rate: Ann's 500 and Bob's 200 euros at 1.1, the lines in France
        assert views[-1]["rows"] == [[770.0 if column.startswith("Customer") else 165.0]], views[-1]["rows"]
    print("  PASS  an amount a key reaches is converted on the rates and calculated sheets, and its table's own columns are shown")


def test_a_keyed_tables_own_column_that_restates_a_converted_amount_leaves_the_amounts_product_on_the_sheet() -> None:
    """The Accuracy review of U1a.2, finding 1 (live on 00552-yej): orders keyed to customers, whose own Points equals
    each order's amount in US dollars wherever it is filled (one cell is enough: Ed's 11 is his 10 euros at 1.1). The
    key's side shows Points as the customers' own column, and U1a.2 took that for the converted amount itself shown, so
    the calculated sheet of "total amount in US dollars of the Gold customers" lost orders' Amount → USD and the
    contract found no record of what the total adds. The product stays; Points is the upload's column, its cells the
    customers' own, beside their key; a column restating another's in another spelling shows its own cells; a column
    restating the key leaves the key named as itself. Contrast: a converted amount a key reaches is shown once."""
    from engine.program.language import Agg, Col, Equals
    from engine.program.lowering import owed
    from engine.program.names import COUNT, SUM
    from tests.test_datasets import _header, sheet_contract

    def sheets(customers, links, program_of):
        _key, _plain, _connected_key, connected = _connected("USD", customers=customers, links=links)
        catalog = connected.catalog
        program = program_of(catalog, _names(catalog))
        views = _trail_record(catalog, program)["views"]
        served = {"views": views, "deterministic": {"owed": owed(program, catalog)}}
        shown = {}
        for view in views:
            provenance = view.get("column_provenance") or []
            heads = [":".join(_header(name, provenance[at] if at < len(provenance) else None)) for at, name in enumerate(view["columns"])]
            shown[view["logical_name"]] = (heads, view["rows"], provenance)
        return catalog, shown, sheet_contract(served, [ORDERS, customers]), views[-1]["rows"]

    def keyed(columns):
        return RequestLinks({"orders": tuple(ORDERS["columns"]), "customers": tuple(columns)}, (PLACE,), (), (KEY,), (MONEY,))

    def gold_usd(catalog, names):
        return Agg(SUM, Col("t0", names.index(f"Amount{ARROW}USD")), "t0", (Equals(Col("t0", names.index(f"Customer{ARROW}Tier")), "gold"),))

    usd = f"orders:Amount{ARROW}USD"
    for points in (["110", "55", "13.4", "20.1", "11"], ["", "", "", "", "11"]):
        customers = {"name": "customers", "columns": ["Customer", "Tier", "Points"],
                     "rows": [[*row, cell] for row, cell in zip(CUSTOMERS["rows"], points)]}
        catalog, shown, broken, total = sheets(customers, keyed(customers["columns"]), gold_usd)
        position = _names(catalog).index(f"Amount{ARROW}USD")
        assert catalog.restated == {("t0", position, "t1"): (0, 2)}, catalog.restated
        heads, rows, provenance = shown["calculated"]
        assert heads.count(usd) == 1 and heads.count("customers:Points") == 1, heads
        assert heads[:4] == ["orders:Customer", "customers:Customer", "customers:Tier", "customers:Points"], heads
        at = heads.index("customers:Points")
        assert provenance[at] == {"kind": "input", "source": "upload", "table": "customers", "column": "Points"}, provenance[at]
        kept = {row[0]: row[at] for row in rows}      # the Gold customers' own cells, blank where they wrote none
        assert kept == {name: (cell or None) for (name, _tier), cell in zip(CUSTOMERS["rows"], points) if _tier == "Gold"}, kept
        assert broken == [], broken
        assert abs(float(total[0][0]) - 134.4) < 1e-9, total            # 100 x 1.1 + 2000 x 0.0067 + 10 x 1.1

    # the customers' Cur restates the orders' Currency in another spelling: the sheet shows the customers' own cells,
    # beside their key's columns, never the orders' "EUR" under customers:Cur
    spelled = {"name": "customers", "columns": ["Customer", "Tier", "Credit", "Cur"],
               "rows": [["Ann", "Gold", "500", "eur"], ["Bob", "Silver", "200", "Eur"], ["Cy", "Gold", "90000", "jpy"],
                        ["Di", "Bronze", "10000", "JPY"], ["Ed", "Gold", "50", "eur"]]}
    _catalog, shown, broken, _total = sheets(spelled, keyed(spelled["columns"]), lambda catalog, names: Agg(
        COUNT, None, "t0", (Equals(Col("t0", names.index(f"Customer{ARROW}Tier")), "gold"),)))
    heads, rows, _provenance = shown["combined"]
    assert heads[:5] == ["orders:Customer", "customers:Customer", "customers:Tier", "customers:Credit", "customers:Cur"], heads
    assert [row[heads.index("customers:Cur")] for row in rows] == ["eur", "Eur", "jpy", "JPY", "eur"], rows
    assert broken == [], broken

    # a customers' column that restates the key leaves the key named as itself on the key's side
    named = {"name": "customers", "columns": ["Customer", "Tier", "Name"], "rows": [[*row, row[0]] for row in CUSTOMERS["rows"]]}
    catalog, shown, broken, _total = sheets(named, keyed(named["columns"]), gold_usd)
    assert not any(position == 0 for (_table, position, _part) in catalog.restated), catalog.restated
    assert shown["combined"][0][:3] == ["orders:Customer", "customers:Customer", "customers:Tier"], shown["combined"][0]
    # Name itself is on no sheet yet (finding 3 of the same review, U1b's: a key's side holds one column a position),
    # and the contract refuses that on every sheet that reads customers
    assert broken and all("the upload 'customers''s columns ['Name'] are not on the sheet" in line for line in broken), broken

    # contrast: a converted amount a key reaches is shown once on its calculated sheet (its text on the key's side)
    credited = {"name": "customers", "columns": ["Customer", "Tier", "Credit", "Cur"],
                "rows": [["Ann", "Gold", "500", "EUR"], ["Bob", "Silver", "200", "EUR"], ["Cy", "Gold", "90000", "JPY"],
                         ["Di", "Bronze", "10000", "JPY"], ["Ed", "Gold", "50", "EUR"]]}
    links = RequestLinks({"orders": tuple(ORDERS["columns"]), "customers": tuple(credited["columns"])}, (PLACE,), (), (KEY,),
                         (MONEY, MoneyLink("customers", 3, None, (2,), ("rate_to_gbp", "rate_to_usd"), AS_OF)))
    _catalog, shown, broken, _total = sheets(credited, links, lambda catalog, names: Agg(
        SUM, Col("t0", names.index(f"Customer{ARROW}Credit{ARROW}USD")), "t0"))
    heads = shown["calculated"][0]
    assert sum(head.endswith(f"Credit{ARROW}USD") for head in heads) == 1, heads
    assert broken == [], broken
    print("  PASS  a keyed table's column restating a converted amount leaves its product on the sheet, shown as the upload's")


def test_a_column_a_keyed_table_holds_twice_or_another_keyed_table_restates_stands_only_on_its_own_tables_side() -> None:
    """The Accuracy review of 40f606bb, finding 1 (live since U1a.2, 00552-yej): a keyed table's column that restates
    one of the orders' was recorded for every key's side, whichever column it restated. Customers holding Tier and a
    Level equal to it took the place of the Tier their own key reaches, and its folded column with it, so "where Tier =
    Gold" failed (unknown column _t0_t1.c8_f) and served no answer; reps' Grade equal to the customers' Tier did the same
    from another key; reps' Client equal to the orders' Customer took the customers' key off their side. A column the
    other table's side holds already is never restated there, and a restating column stands on its own table's side
    only. Contrast: U1a.1's answers; the twin itself is on no sheet yet (U1b's: a side holds one column a position),
    and the contract refuses that."""
    from engine.program.language import Agg, Col, Equals
    from engine.program.lowering import owed
    from engine.program.names import COUNT, SUM
    from tests.test_datasets import _header, sheet_contract

    rep = KeyLink("orders", "Rep", 4, "reps", "Rep", 0)
    orders = {"name": "orders", "columns": [*ORDERS["columns"], "Rep"],
              "rows": [[*row, code] for row, code in zip(ORDERS["rows"], ["r1", "r2", "r3", "r4", "r5"])]}

    def sheets(customers, others, program_of):
        tables = [orders if others else ORDERS, customers, *others]
        links = RequestLinks({table["name"]: tuple(table["columns"]) for table in tables}, (PLACE,), (),
                             (KEY, rep) if others else (KEY,), (MONEY,))
        _key, _plain, _connected_key, connected = _connected("USD", customers=customers, links=links,
                                                             orders=tables[0], others=tuple(others))
        catalog = connected.catalog
        program = program_of(catalog, _names(catalog))
        views = _trail_record(catalog, program)["views"]
        served = {"views": views, "deterministic": {"owed": owed(program, catalog)}}
        shown = {}
        for view in views:
            provenance = view.get("column_provenance") or []
            shown[view["logical_name"]] = ([":".join(_header(name, provenance[at] if at < len(provenance) else None))
                                            for at, name in enumerate(view["columns"])], view["rows"])
        return catalog, shown, sheet_contract(served, tables), views[-1]["rows"]

    def gold(names):
        return (Equals(Col("t0", names.index(f"Customer{ARROW}Tier")), "gold"),)

    def usd_of_gold(catalog, names):
        return Agg(SUM, Col("t0", names.index(f"Amount{ARROW}USD")), "t0", gold(names))

    def count_of_gold(catalog, names):
        return Agg(COUNT, None, "t0", gold(names))

    # the twins: customers' Level equals their Tier on every line, in its spelling or in capitals
    for level in (lambda tier: tier, str.upper):
        twins = {"name": "customers", "columns": ["Customer", "Tier", "Level"], "rows": [[*row, level(row[1])] for row in CUSTOMERS["rows"]]}
        for program_of, answer in ((count_of_gold, 3), (usd_of_gold, 134.4)):
            catalog, shown, broken, total = sheets(twins, [], program_of)
            tier = _names(catalog).index(f"Customer{ARROW}Tier")
            assert not any(position == tier for (_table, position, _part) in catalog.restated), catalog.restated
            assert abs(float(total[0][0]) - answer) < 1e-9, total
            assert shown["combined"][0][:3] == ["orders:Customer", "customers:Customer", "customers:Tier"], shown["combined"][0]
            assert all("customers:Level" not in heads for heads, _rows in shown.values()), shown
            assert broken and all("the upload 'customers''s columns ['Level'] are not on the sheet" in line for line in broken), broken

    # the fan: reps' Grade equals the Tier the customers' key reaches; the reps' side keeps Grade, the customers' Tier
    reps = {"name": "reps", "columns": ["Rep", "Office", "Grade"],
            "rows": [["r1", "Oslo", "Gold"], ["r2", "Rome", "Silver"], ["r3", "Oslo", "Gold"], ["r4", "Bonn", "Bronze"], ["r5", "Rome", "Gold"]]}
    for program_of, answer in ((count_of_gold, 3), (usd_of_gold, 134.4)):
        catalog, shown, broken, total = sheets(CUSTOMERS, [reps], program_of)
        assert abs(float(total[0][0]) - answer) < 1e-9, total
        assert "customers:Tier" in shown["combined"][0] and "reps:Grade" not in shown["combined"][0], shown["combined"][0]
        assert broken == [], broken
    catalog, shown, broken, total = sheets(CUSTOMERS, [reps], lambda catalog, names: Agg(COUNT, None, "t0", (
        *gold(names), Equals(Col("t0", names.index(f"Rep{ARROW}Office")), "oslo"))))
    heads = shown["combined"][0]
    assert total == [[2]] and heads.count("customers:Tier") == 1 and heads.count("reps:Grade") == 1, (total, heads)
    assert broken == [], broken

    # another key's column: reps' Client equals the orders' Customer, the customers' key, in capitals
    reps = {"name": "reps", "columns": ["Rep", "Office", "Client"],
            "rows": [["r1", "Oslo", "ANN"], ["r2", "Rome", "BOB"], ["r3", "Oslo", "CY"], ["r4", "Bonn", "DI"], ["r5", "Rome", "ED"]]}
    catalog, shown, broken, total = sheets(CUSTOMERS, [reps], count_of_gold)
    assert total == [[3]] and shown["combined"][0][:3] == ["orders:Customer", "customers:Customer", "customers:Tier"], shown["combined"][0]
    assert "reps:Client" not in shown["combined"][0] and broken == [], (shown["combined"][0], broken)
    catalog, shown, broken, total = sheets(CUSTOMERS, [reps], lambda catalog, names: Agg(COUNT, None, "t0", (
        *gold(names), Equals(Col("t0", names.index(f"Rep{ARROW}Office")), "oslo"))))
    heads, rows = shown["combined"]
    assert total == [[2]] and heads.count("customers:Customer") == 1 and heads.count("reps:Client") == 1, (total, heads)
    assert [row[heads.index("reps:Client")] for row in rows] == ["ANN", "BOB", "CY", "DI", "ED"], rows
    assert [row[heads.index("customers:Customer")] for row in rows] == ["Ann", "Bob", "Cy", "Di", "Ed"], rows
    assert broken == [], broken
    print("  PASS  a column a keyed table holds twice, or another keyed table restates, stands only on its own table's side")


def test_a_keyed_tables_own_column_that_keys_a_third_table_stands_on_its_own_tables_side() -> None:
    """Production's demo (release 89e23b0c, 2026-12-16): the owner's customers' "name" keys his saved reference table
    "name", and the combined sheet of "top 3 cities by total amount" showed the customers without their name. A column
    a key holds was put on the side of the table at the end of its chain of keys (Catalog.identities), so a customers'
    own column that keys a third table was that table's: left off the customers' side, and on the third table's side
    when read, the orders joined to the tiers with the customers they pass through on no sheet. A column a key holds
    stands on the side of the table whose own column it is (Catalog.owner), each table its chain passes through is a
    side of the combined sheet, and a side's key is that table's own key cell of each line, through the chain.
    Contrast: the orders' own key and a column of the customers that keys nothing, as before."""
    from engine.program.language import Agg, Breakdown, Col, Equals
    from engine.program.lowering import owed
    from engine.program.names import COUNT, SUM
    from tests.test_datasets import _header, sheet_contract

    customers = {"name": "customers", "columns": ["Customer", "Tier", "Region"],
                 "rows": [["Ann", "Gold", "North"], ["Bob", "Silver", "South"], ["Cy", "Gold", "South"], ["Di", "Bronze", "North"], ["Ed", "Gold", "East"]]}
    tiers = {"name": "tiers", "columns": ["Tier", "Discount"], "rows": [["Gold", "10"], ["Silver", "5"], ["Bronze", "0"]]}
    tables = [ORDERS, customers, tiers]
    links = RequestLinks({table["name"]: tuple(table["columns"]) for table in tables}, (PLACE,), (),
                         (KEY, KeyLink("customers", "Tier", 1, "tiers", "Tier", 0)), (MONEY,))
    _key, _plain, _connected_key, connected = _connected("USD", customers=customers, links=links, others=(tiers,))
    catalog = connected.catalog
    names = _names(catalog)
    at = {name: names.index(name) for name in (f"Customer{ARROW}Tier", f"Customer{ARROW}Region", f"Customer{ARROW}Tier{ARROW}Discount")}

    def sheets(program):
        views = _trail_record(catalog, program)["views"]
        served = {"views": views, "deterministic": {"owed": owed(program, catalog)}}
        combined = next(view for view in views if view["logical_name"] == "combined")
        provenance = combined.get("column_provenance") or []
        heads = [":".join(_header(name, provenance[i] if i < len(provenance) else None)) for i, name in enumerate(combined["columns"])]
        return heads, combined["rows"], sheet_contract(served, tables), views[-1]["rows"]

    customers_whole = ["customers:Customer", "customers:Tier", "customers:Region"]
    # the demo's case: a column of the customers read, and their Tier (a key into the tiers) on their side
    heads, rows, broken, answer = sheets(Breakdown(SUM, Col("t0", 2), "t0", (Col("t0", at[f"Customer{ARROW}Region"]),)))
    assert all(head in heads for head in customers_whole) and not any(head.startswith("tiers:") for head in heads), heads
    assert broken == [] and sorted(map(tuple, answer)) == [("East", 10), ("North", 3100), ("South", 2050)], (broken, answer)
    tier = heads.index("customers:Tier")
    assert [row[tier] for row in rows] == ["Gold", "Silver", "Gold", "Bronze", "Gold"], rows
    # the Tier read: the customers' own column, on their side, under their name
    heads, rows, broken, answer = sheets(Agg(COUNT, None, "t0", (Equals(Col("t0", at[f"Customer{ARROW}Tier"]), "gold"),)))
    assert all(head in heads for head in customers_whole) and not any(head.startswith("tiers:") for head in heads), heads
    assert broken == [] and answer == [[3]], (broken, answer)
    # a column of the tiers read: the orders reach it through the customers, both tables on the sheet, each whole
    heads, rows, broken, answer = sheets(Breakdown(SUM, Col("t0", 2), "t0", (Col("t0", at[f"Customer{ARROW}Tier{ARROW}Discount"]),)))
    assert all(head in heads for head in (*customers_whole, "tiers:Tier", "tiers:Discount")), heads
    assert heads.index("customers:Customer") < heads.index("tiers:Tier"), heads
    tier, key = heads.index("customers:Tier"), heads.index("tiers:Tier")
    assert [row[key] for row in rows] == [row[tier] for row in rows] == ["Gold", "Silver", "Gold", "Bronze", "Gold"], rows
    assert broken == [] and sorted(map(tuple, answer)) == [("0", 3000), ("10", 2110), ("5", 50)], (broken, answer)
    # damaged: an order beside another customer's line that agrees on every column the reading reads, on every sheet, so
    # each sheet reads the one before and each side is a line of its table; the contract reads the side's key against the
    # order's own key (the Accuracy review's S1 and S2, 2026-12-16: both passed with no message)
    import copy

    def beside(program, order, line):
        views = _trail_record(catalog, program)["views"]
        served = copy.deepcopy({"views": views, "deterministic": {"owed": owed(program, catalog)}})
        for view in served["views"]:
            shown = [":".join(_header(name, badge)) for name, badge in zip(view["columns"], view.get("column_provenance") or [])]
            if "orders:Customer" not in shown:
                continue
            for row in view["rows"]:
                if row[shown.index("orders:Customer")] == order:
                    for head, cell in zip(customers_whole, line):
                        if head in shown:
                            row[shown.index(head)] = cell
        return sheet_contract(served, tables)

    broken = beside(Breakdown(SUM, Col("t0", 2), "t0", (Col("t0", at[f"Customer{ARROW}Region"]),)), "Ann", ["Di", "Bronze", "North"])
    assert any("'Customer' reads 'Di' on a line whose 'Customer' is 'Ann'" in message for message in broken), broken
    broken = beside(Breakdown(SUM, Col("t0", 2), "t0", (Col("t0", at[f"Customer{ARROW}Tier{ARROW}Discount"]),)), "Cy", ["Ann", "Gold", "North"])
    assert any("'Customer' reads 'Ann' on a line whose 'Customer' is 'Cy'" in message for message in broken), broken
    print("  PASS  a keyed table's own column that keys a third table stands on its own table's side; the chain's tables each whole")


def test_a_table_two_keys_reach_is_on_the_combined_sheet_by_the_key_the_reading_reads() -> None:
    """The Accuracy review's outside cases (2026-12-16, D1 and D2): the orders' Plan and the customers' Tier both key the
    tiers. "Total amount by the Plan's discount" read the Plan's tiers alone, and its combined sheet showed the
    customers' tiers first, beside each order's customer, with the customers on no sheet: the side was the tiers
    whichever key reached them. A table reached by two keys is reached twice, and the combined sheet shows it as the
    chain of keys the reading reads reaches it: the Plan's tiers beside the Plan; the customers' Tier's tiers with
    the customers they pass through. Both read (C3, D3 of the same review) is the next sheets commit's."""
    from engine.program.language import Breakdown, Col
    from engine.program.lowering import owed
    from engine.program.names import SUM
    from tests.test_datasets import _header, sheet_contract

    customers = {"name": "customers", "columns": ["Customer", "Tier", "Region"],
                 "rows": [["Ann", "Gold", "North"], ["Bob", "Silver", "South"], ["Cy", "Gold", "South"], ["Di", "Bronze", "North"], ["Ed", "Gold", "East"]]}
    tiers = {"name": "tiers", "columns": ["Tier", "Discount"], "rows": [["Gold", "10"], ["Silver", "5"], ["Bronze", "0"]]}
    orders = {"name": "orders", "columns": [*ORDERS["columns"], "Plan"],
              "rows": [[*row, plan] for row, plan in zip(ORDERS["rows"], ["Silver", "Silver", "Gold", "Bronze", "Gold"])]}
    tables = [orders, customers, tiers]
    plan = len(ORDERS["columns"])
    links = RequestLinks({table["name"]: tuple(table["columns"]) for table in tables}, (PLACE,), (),
                         (KEY, KeyLink("customers", "Tier", 1, "tiers", "Tier", 0), KeyLink("orders", "Plan", plan, "tiers", "Tier", 0)), (MONEY,))
    _key, _plain, _connected_key, connected = _connected("USD", customers=customers, links=links, orders=orders, others=(tiers,))
    catalog = connected.catalog
    names = _names(catalog)

    def sheets(column):
        program = Breakdown(SUM, Col("t0", 2), "t0", (Col("t0", names.index(column)),))
        views = _trail_record(catalog, program)["views"]
        served = {"views": views, "deterministic": {"owed": owed(program, catalog)}}
        combined = next(view for view in views if view["logical_name"] == "combined")
        provenance = combined.get("column_provenance") or []
        heads = [":".join(_header(name, provenance[i] if i < len(provenance) else None)) for i, name in enumerate(combined["columns"])]
        return heads, combined["rows"], sheet_contract(served, tables), sorted(map(tuple, views[-1]["rows"]))

    # the Plan's discount: the Plan's tiers beside the Plan, no customer and no customer's tier
    heads, rows, broken, answer = sheets(f"Plan{ARROW}Discount")
    assert heads.count("tiers:Tier") == 1 and not any(head.startswith("customers:") for head in heads), heads
    assert heads.index("orders:Plan") < heads.index("tiers:Tier"), heads
    assert [row[heads.index("tiers:Tier")] for row in rows] == ["Silver", "Silver", "Gold", "Bronze", "Gold"], rows
    assert broken == [] and answer == [("0", 3000), ("10", 2010), ("5", 150)], (broken, answer)
    # the customers' tier's discount: the customers whole and their Tier's tiers, not the Plan's
    heads, rows, broken, answer = sheets(f"Customer{ARROW}Tier{ARROW}Discount")
    assert heads.count("tiers:Tier") == 1 and all(head in heads for head in ("customers:Customer", "customers:Tier", "customers:Region")), heads
    assert [row[heads.index("tiers:Tier")] for row in rows] == [row[heads.index("customers:Tier")] for row in rows] == ["Gold", "Silver", "Gold", "Bronze", "Gold"], rows
    assert broken == [] and answer == [("0", 3000), ("10", 2110), ("5", 50)], (broken, answer)
    print("  PASS  a table two keys reach is on the combined sheet by the key the reading reads")


def test_two_sides_of_one_table_on_one_sheet_are_headed_by_their_keys() -> None:
    """The Accuracy review's outside cases C3, D3, L5 and K2 (2026-12-16): a table a reading reaches by two keys is two
    sides of the combined sheet. Read at once, the Plan's tiers and the customer's tier's were both headed "tiers:
    Tier", "tiers: Discount", the filter read "where Discount = '5' and Discount = '10'", and the sheet contract read
    the two as one line of the tiers ("is no line of 'tiers'"), a right answer disagreeing with its own sheet; the
    customer's and the referrer's customers line likewise. Each column of a table reached twice is headed by the key
    its side is reached through, in the request's words ("Discount (Plan)", "Region (Referrer)"), badged as the
    table's, and each side is a line of the table by its own key; a table reached once keeps its plain names (the
    previous test). And a side's columns stand together: the tiers' and the regions' columns, both two keys away,
    stood interleaved by their places. Damaged, a side's line is caught as no line of the table through its key."""
    import copy

    from engine.program.language import Agg, Breakdown, Col, Equals
    from engine.program.lowering import owed
    from engine.program.names import COUNT, SUM
    from tests.test_datasets import _header, sheet_contract

    customers = {"name": "customers", "columns": ["Customer", "Tier", "Region"],
                 "rows": [["Ann", "Gold", "North"], ["Bob", "Silver", "South"], ["Cy", "Gold", "South"], ["Di", "Bronze", "North"], ["Ed", "Gold", "East"]]}
    tiers = {"name": "tiers", "columns": ["Tier", "Discount"], "rows": [["Gold", "10"], ["Silver", "5"], ["Bronze", "0"]]}

    def run(tables, keys, program_of):
        links = RequestLinks({table["name"]: tuple(table["columns"]) for table in tables}, (PLACE,), (), (KEY, *keys), (MONEY,))
        others = tuple(table for table in tables if table["name"] not in ("orders", "customers"))
        connected = _connected("USD", customers=customers, links=links, orders=tables[0], others=others)[3]
        catalog = connected.catalog
        names = _names(catalog)
        program = program_of(lambda name: Col("t0", names.index(name)))
        views = _trail_record(catalog, program)["views"]
        served = {"views": views, "deterministic": {"owed": owed(program, catalog)}}
        combined = next(view for view in views if view["logical_name"] == "combined")
        provenance = combined.get("column_provenance") or []
        heads = [":".join(_header(name, provenance[i] if i < len(provenance) else None)) for i, name in enumerate(combined["columns"])]
        return heads, served, views, sheet_contract(served, tables), sorted(map(tuple, views[-1]["rows"]))

    # The eleventh outside review (2026-12-17): the deployed checker caught 5 of 7 independent damages. With a matched
    # customer's Region blank, the customer's whole side erased leaves the total by Region as it was, and a side whose
    # key column lost the column that reaches it was read by no key check: both passed. A matched key's side is a line of
    # its table, and a combined sheet shows the column each side is reached through.
    customers["rows"][0][2] = None             # run() reads this table: blanked here, put back below
    blank = customers
    heads, served, views, broken, _ = run(
        [ORDERS, blank], (), lambda col: Breakdown(SUM, col("Amount"), "t0", (col(f"Customer{ARROW}Region"),)))
    assert not broken, broken
    for damage, said in (("blank", "no 'Customer' for the matched key 'Ann'"), ("missing link", "shows no key reaching 'customers'")):
        dropped = copy.deepcopy(served)
        joined = next(view for view in dropped["views"] if view["logical_name"] == "combined")
        row = next(line for line in joined["rows"] if line[heads.index("orders:Customer")] == "Ann")
        if damage == "blank":
            for at, head in enumerate(heads):
                if head.startswith("customers:"):
                    row[at] = None
        else:
            joined["column_provenance"][heads.index("customers:Customer")].pop("reached_by")
        messages = sheet_contract(dropped, [ORDERS, blank])
        assert any(said in message for message in messages), (damage, messages)
    # contrastive: an order whose customer the customers do not hold has no side, and is no damage
    stranger = copy.deepcopy(served)
    joined = next(view for view in stranger["views"] if view["logical_name"] == "combined")
    row = next(line for line in joined["rows"] if line[heads.index("orders:Customer")] == "Ann")
    for at, head in enumerate(heads):
        if head.startswith("customers:"):
            row[at] = None
    row[heads.index("orders:Customer")] = "Zed"
    assert not [message for message in sheet_contract(stranger, [ORDERS, blank]) if "matched key" in message or "no key reaching" in message]
    customers["rows"][0][2] = "North"

    # the orders' Plan and the customers' Tier both key the tiers; both discounts read: Ann, Silver by Plan (5) and Gold
    # by tier (10), is the one order
    orders = {"name": "orders", "columns": [*ORDERS["columns"], "Plan"],
              "rows": [[*row, plan] for row, plan in zip(ORDERS["rows"], ["Silver", "Silver", "Gold", "Bronze", "Gold"])]}
    plan = len(ORDERS["columns"])
    heads, served, views, broken, answer = run(
        [orders, customers, tiers], (KeyLink("customers", "Tier", 1, "tiers", "Tier", 0), KeyLink("orders", "Plan", plan, "tiers", "Tier", 0)),
        lambda at: Agg(COUNT, None, "t0", (Equals(at(f"Plan{ARROW}Discount"), "5"), Equals(at(f"Customer{ARROW}Tier{ARROW}Discount"), "10"))))
    for head in ("tiers:Tier (Plan)", "tiers:Discount (Plan)", f"tiers:Tier (Customer{ARROW}Tier)", f"tiers:Discount (Customer{ARROW}Tier)"):
        assert heads.count(head) == 1, (head, heads)
    assert not any(head in ("tiers:Tier", "tiers:Discount") for head in heads), heads
    label = next(view["label"] for view in views if view["op"] == "filter")
    assert "Discount (Plan) = '5'" in label and f"Discount (Customer{ARROW}Tier) = '10'" in label, label
    assert broken == [] and answer == [(1,)], (broken, answer)
    # damaged: the Plan's discount of Ann's order read 10, a tier the Plan's Silver does not have
    damaged = copy.deepcopy(served)
    combined = next(view for view in damaged["views"] if view["logical_name"] == "combined")
    combined["rows"][0][heads.index("tiers:Discount (Plan)")] = "10"
    assert any("is no line of 'tiers' through Plan" in message for message in sheet_contract(damaged, [orders, customers, tiers])), \
        sheet_contract(damaged, [orders, customers, tiers])
    # damaged: the two sides swapped, the customer's tier under the Plan's heading and the Plan's under the customer's:
    # each a line of the tiers, neither the line its key names
    # on every sheet that shows them, so that each sheet still reads the one before it
    swapped = copy.deepcopy(served)
    for view in swapped["views"]:
        shown = [":".join(_header(name, badge)) for name, badge in zip(view["columns"], view.get("column_provenance") or [])]
        for name in ("Tier", "Discount"):
            if f"tiers:{name} (Plan)" in shown and f"tiers:{name} (Customer{ARROW}Tier)" in shown:
                one, other = shown.index(f"tiers:{name} (Plan)"), shown.index(f"tiers:{name} (Customer{ARROW}Tier)")
                for row in view["rows"]:
                    row[one], row[other] = row[other], row[one]
    messages = sheet_contract(swapped, [orders, customers, tiers])
    assert any("on a line whose 'Plan' is" in message or "two keys for the 'Plan'" in message for message in messages), messages

    # two keys of the orders into the customers: the customer's and the referrer's Region, two sides of the customers
    orders = {"name": "orders", "columns": [*ORDERS["columns"], "Referrer"],
              "rows": [[*row, referrer] for row, referrer in zip(ORDERS["rows"], ["Bob", "Ann", "Ann", "Cy", "Di"])]}
    referrer = (KeyLink("orders", "Referrer", len(ORDERS["columns"]), "customers", "Customer", 0), KeyLink("customers", "Tier", 1, "tiers", "Tier", 0))
    heads, served, views, broken, answer = run(
        [orders, customers, tiers], referrer,
        lambda at: Breakdown(SUM, Col("t0", 2), "t0", (at(f"Customer{ARROW}Region"), at(f"Referrer{ARROW}Region"))))
    for head in ("customers:Region (Customer)", "customers:Region (Referrer)", "customers:Customer (Customer)", "customers:Customer (Referrer)"):
        assert heads.count(head) == 1, (head, heads)
    assert broken == [] and answer == [("East", "North", 10), ("North", "South", 3100), ("South", "North", 2050)], (broken, answer)
    # the tiers reached once, through the customers reached twice: the referrer's tier's Discount is headed by its key on
    # every sheet, the total's among them, where it read "Discount" beside "Region (Customer)" (the review's Q2)
    heads, served, views, broken, answer = run(
        [orders, customers, tiers], referrer,
        lambda at: Breakdown(SUM, Col("t0", 2), "t0", (at(f"Customer{ARROW}Region"), at(f"Referrer{ARROW}Tier{ARROW}Discount"))))
    assert f"tiers:Discount (Referrer{ARROW}Tier)" in heads and "tiers:Discount" not in heads, heads
    total = views[-2] if views[-1]["op"] in ("sort", "select") else views[-1]
    assert f"Discount (Referrer{ARROW}Tier)" in total["columns"], total["columns"]
    assert broken == [], broken

    # a second branch off the chain: the customers' Region keys the regions; the tiers' and the regions' columns stand
    # each with their own table's
    regions = {"name": "regions", "columns": ["Region", "Manager"], "rows": [["North", "Nia"], ["South", "Sam"], ["East", "Eve"]]}
    heads, served, views, broken, answer = run(
        [ORDERS, customers, tiers, regions],
        (KeyLink("customers", "Tier", 1, "tiers", "Tier", 0), KeyLink("customers", "Region", 2, "regions", "Region", 0)),
        lambda at: Breakdown(SUM, Col("t0", 2), "t0", (at(f"Customer{ARROW}Region{ARROW}Manager"), at(f"Customer{ARROW}Tier{ARROW}Discount"))))
    sides = [head for head in heads if head.startswith(("tiers:", "regions:"))]
    assert sides in (["tiers:Tier", "tiers:Discount", "regions:Region", "regions:Manager"],
                     ["regions:Region", "regions:Manager", "tiers:Tier", "tiers:Discount"]), heads
    assert broken == [], broken
    print("  PASS  two sides of one table on one sheet are headed by their keys, each a line of the table by its key; a side's columns together")


def test_a_difference_and_a_total_across_columns_are_headed_as_a_spreadsheet_writes_them() -> None:
    """The Chrome check of U1a.2 (2026-12-16): orders-tiers' discount sheet on 00552-yej was headed
    "blank_zero(amount → USD) - ((amount → USD * discount_percent) / 100)", the engine's name for reading a blank side
    of + and - as 0 shown as a function in the formula. A spreadsheet's + and - read a blank so already, so a difference,
    a total across columns and the total of either are headed by their columns and operators alone, and the sheet
    contract refuses a header calling a function only the engine has. Contrast: a ratio, which reads no blank as 0, is
    headed as before."""
    from copy import deepcopy

    from engine.program.language import Across, Agg, Col, RowArithmetic
    from engine.program.lowering import owed
    from engine.program.names import MINUS, OVER, SUM
    from tests.test_datasets import sheet_contract

    _key, _plain, _connected_key, connected = _connected("USD")
    catalog = connected.catalog
    usd = _names(catalog).index(f"Amount{ARROW}USD")
    for program, heads in (
            (Agg(SUM, RowArithmetic(Col("t0", usd), MINUS, Col("t0", 2)), "t0"),
             [f"Amount{ARROW}USD - Amount", f"SUM(Amount{ARROW}USD - Amount)"]),
            (Agg(SUM, Across((Col("t0", 2), Col("t0", usd))), "t0"),
             [f"Amount + Amount{ARROW}USD", f"SUM(Amount + Amount{ARROW}USD)"]),
            (Agg(SUM, RowArithmetic(Col("t0", usd), OVER, Col("t0", 2)), "t0"),
             [f"Amount{ARROW}USD / Amount", f"SUM(Amount{ARROW}USD / Amount)"])):
        views = _trail_record(catalog, program)["views"]
        shown = [view["columns"][-1] for view in views if view["logical_name"] in ("calculated_2", "total")]
        assert shown == heads, shown
        served = {"views": views, "deterministic": {"owed": owed(program, catalog)}}
        assert sheet_contract(served, [ORDERS, CUSTOMERS]) == [], sheet_contract(served, [ORDERS, CUSTOMERS])
    # the observed reason: the difference headed by the engine's function, as 00552-yej served it
    program = Agg(SUM, RowArithmetic(Col("t0", usd), MINUS, Col("t0", 2)), "t0")
    damaged = deepcopy({"views": _trail_record(catalog, program)["views"], "deterministic": {"owed": owed(program, catalog)}})
    for view in damaged["views"]:
        view["columns"] = [f"blank_zero(Amount{ARROW}USD) - blank_zero(Amount)" if column == f"Amount{ARROW}USD - Amount"
                           else column for column in view["columns"]]
    assert any("a formula names a function only the engine has: ['blank_zero(Amount → USD) - blank_zero(Amount)']" in line
               for line in sheet_contract(damaged, [ORDERS, CUSTOMERS])), sheet_contract(damaged, [ORDERS, CUSTOMERS])
    print("  PASS  a difference and a total across columns are headed by their columns, and no header calls an engine function")


def test_an_anchored_reading_and_an_absence_keep_the_uploads_columns_in_the_requests_words() -> None:
    """"How many orders have a larger amount than Bob's?" crosses Bob's amount onto the lines and keeps those above it.
    Its sheets kept only the columns the reading reads (the upload's City and Currency dropped), showed three one-value
    sheets "anchor 1 result", "anchor 1 top results", "anchor 1 value", headed Bob's amount "Amount" beside each line's
    Amount, and labelled the filter "where t0___role = 'record' and (t0__c2_n > anchor_1 and (t0__c0_f is empty or
    t0__c0_f != 'bob'))"; the absence's sheets did the same, "held 1 result" among them (2026-12-16). The lines keep
    every column of the upload, a selection or ordering that repeats its sheet is none, Bob's amount is headed by the
    condition it was kept by and the filter names it so in brackets, the cross is named by what it puts beside each
    line, and the one join is shown once. The absence's result keeps the customers' Tier and its step is named by the
    lines it keeps; a yes/no comparing two lines' cells heads each by the condition it was kept by."""
    from engine.program.language import Absent, Agg, Check, Col, CompareLine, Equals, Show
    from engine.program.lowering import owed
    from engine.program.names import COUNT, GT, VERSUS
    from tests.test_datasets import _header, sheet_contract

    _key, _plain, _connected_key, connected = _connected()
    catalog = connected.catalog
    names = _names(catalog)
    amount, customer, city = (Col("t0", names.index(name)) for name in ("Amount", "Customer", "City"))
    tier = Col("t0", names.index(f"Customer{ARROW}Tier"))
    bob = "Amount where Customer = 'Bob'"
    for program, joined, label in (
            (Agg(COUNT, None, "t0", (CompareLine(amount, GT, customer, "bob"),)), False,
             f"where Amount > [{bob}] and (Customer is empty or Customer != 'Bob')"),
            (Agg(COUNT, None, "t0", (CompareLine(amount, GT, customer, "bob"), Equals(tier, "gold"))), True,
             f"where Amount > [{bob}] and (Customer is empty or Customer != 'Bob') and Tier = 'Gold'")):
        views = _trail_record(catalog, program)["views"]
        served = {"views": views, "deterministic": {"owed": owed(program, catalog)}}
        assert sheet_contract(served, [ORDERS, CUSTOMERS]) == [], sheet_contract(served, [ORDERS, CUSTOMERS])
        assert [view["op"] for view in views] == [*(["join"] if joined else []), "filter", "cross", "filter", "group_agg"], \
            [(view["op"], view["label"]) for view in views]
        crossed = next(view for view in views if view["op"] == "cross")
        heads = [_header(column, badge)[1] for column, badge in zip(crossed["columns"], crossed["column_provenance"])]
        assert {"Customer", "City", "Amount", "Currency"} <= set(heads) and heads[-1] == bob, heads
        assert crossed["label"] == f"beside {bob}", crossed["label"]
        assert crossed["column_provenance"][-1]["kind"] == "derived", crossed["column_provenance"][-1]
        assert next(view for view in views if view["op"] == "filter" and view["inputs"] == [f"t_{crossed['logical_name']}"])["label"] == label
    key = Col("t1", 0)
    views = _trail_record(catalog, Show("t1", (key,), (), listing=True, absent=Absent(key, customer, (Equals(city, "paris"),))))["views"]
    absent = next(view for view in views if view["op"] == "anti_join")
    assert [_header(column, badge)[1] for column, badge in zip(absent["columns"], absent["column_provenance"])] == ["Customer", "Tier"], absent["columns"]
    assert absent["label"] == "whose Customer is on no line where City = 'Paris' and Customer is not empty", absent["label"]
    assert not any(view["op"] == "select" and not view["is_output"] for view in views), [(view["op"], view["label"]) for view in views]
    # a yes/no comparing two lines' cells: each headed by the condition it was kept by, where it read `value_1 > value_2`
    # (U1b's count: 15 of 742 served dev answers), and no "1 value" or "2 value" sheet selecting a figure as it is
    ann = Check(VERSUS, Show("t0", (amount,), (Equals(customer, "ann"),)), GT, right=Show("t0", (amount,), (Equals(customer, "bob"),)))
    views = _trail_record(catalog, ann)["views"]
    served = {"views": views, "deterministic": {"owed": owed(ann, catalog)}}
    assert sheet_contract(served, [ORDERS, CUSTOMERS]) == [], sheet_contract(served, [ORDERS, CUSTOMERS])
    assert [view["op"] for view in views] == ["filter", "filter", "cross", "convert", "select"], [(view["op"], view["label"]) for view in views]
    assert next(view for view in views if view["op"] == "convert")["columns"][-1] == \
        "[Amount where Customer = 'Ann'] > [Amount where Customer = 'Bob']", views
    print("  PASS  an anchored reading and an absence keep the upload's columns, in the request's words")


# The engine's own words a sheet must never show a person: a store column (`_t0__c3_f`, `c6_w`), a plan's name (`value`,
# `value_1`, `key_0`, "1 top results"), an anchor's (`anchor_1`), a function only the plan calls, SQL's spelling
_ENGINE_WORDS = re.compile(r"\bt\d+_|_c\d+|\bc\d+_[a-z]\b|LIKE|%|\bvalue_\d|\b\d+ (value|result|results|top results|crossed)\b"
                           r"|anchor|held_|_role|IS (NOT )?NULL|\bkey_\d|year_month\(|blank_zero|__|\bNULL\b|\bvalue\b")


def _census():
    """(catalog, the uploads, [(title, program)]): every condition, as a count and as a listing, and every program form
    that reads one, on an events table whose Notes are prose (catalog.PROSE_WORDS) and a desks table of two bands, each
    over its lines and a subtotal, as the decoder offers each."""
    from engine.program import names as N
    from engine.program.language import (Absent, Across, Agg, Between, Breakdown, Calc, Check, Col, Compare, CompareColumns, CompareLength, CompareLine, CompareOwn,
                                         Contains, DateOf, Either, Equals, Groups, InPeriod, InSection, InYears, IsBlank, IsNumber, LineOrder,
                                         Named, NotEquals, OneOf, OnLine, PercentOf, PeriodSpan, Rank, RowArithmetic, Show, Size, Stated, Taken, Words)
    from engine.program.language import InHours
    from engine.program.language import Both
    from engine.sheet.names import P_MONTH, P_YEAR

    events = {"name": "events", "columns": ["Name", "Day", "Year", "Score", "Bonus", "Mixed", "Notes", "Seen"],
              "rows": [["Ann", "2024-01-05", "2019", "7", "2", "12", "a quick note here today", "2024-01-05 08:30:00"],
                       ["Bob", "2024-02-10", "2020", "4", "5", "n/a", "short one", "2024-02-10 09:15:00"],
                       ["Cy", "2024-02-20", "2021", "9", "1", "", "a much longer note than the others", "2024-02-20 18:05:00"],
                       ["Di", "2025-03-01", "2022", "2", "8", "30", "two words were enough here", "2025-03-01 09:40:00"],
                       ["Bo", "2025-03-15", "2023", "6", "6", "x", "one more note for good measure", ""]]}
    grid = [["Desk", "Amount", "Currency"], ["Steel"], ["East", 1, "USD"], ["West", 2, "EUR"], ["Subtotal Steel", 3],
            ["Concrete"], ["North", 4, "USD"], ["South", 5, "USD"], ["Subtotal Concrete", 9], ["Total", 12]]
    desks = {"name": "desks", "columns": grid[0], "rows": [[str(cell) for cell in row] + [""] * (3 - len(row)) for row in grid[1:]],
             "grid": {"name": "desks", "rows": grid, "rowStyles": [[1, 1, 1, 0, 0], [5, 1, 1, 0, 0]]}}
    # tickets opened and closed: the days between two date columns of a line (2026-12-23), a table of two dates
    tickets = {"name": "tickets", "columns": ["Ticket", "Opened", "Closed"],
               "rows": [["k1", "2024-01-01", "2024-01-11"], ["k2", "2024-02-27", "2024-03-02"], ["k3", "2024-05-05", ""], ["k4", "2024-09-20", "2024-09-15"]]}
    _use_fake_reader()
    _key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(normalize_tables([events, desks, tickets])))
    catalog = plain.catalog
    assert catalog.table("t1").table.bands == ((2, "Steel"), (6, "Concrete")), catalog.table("t1").table.bands
    C = {name: Col("t0", _names(catalog).index(name)) for name in events["columns"]}
    D = {name: Col("t1", _names(catalog, "t1").index(name)) for name in desks["columns"]}
    score, bonus, name, amount = C["Score"], C["Bonus"], C["Name"], D["Amount"]
    in_2024 = InPeriod(C["Day"], PeriodSpan(P_YEAR, "2024-01-01", "2024-12-31"))
    conditions = {
        "equals": Equals(name, "bob"), "one of": OneOf(name, ("ann", "bob")), "not equals": NotEquals(name, "bob"),
        "contains": Contains(name, "o"), "starts": Contains(name, "b", N.STARTS), "ends": Contains(name, "y", N.ENDS),
        "not contains": Contains(name, "o", negated=True), "not starts": Contains(name, "b", N.STARTS, negated=True),
        "in period": InPeriod(C["Day"], PeriodSpan(P_MONTH, "2024-02-01", "2024-02-29")),
        "in years": InYears(C["Year"], PeriodSpan(P_YEAR, "2020-01-01", "2021-12-31")),
        "compare": Compare(score, N.GT, 5), "between": Between(score, 3, 7), "compare columns": CompareColumns(score, N.GT, bonus),
        "compare line": CompareLine(score, N.GT, name, "bob"), "line order": CompareLine(LineOrder("t0"), N.GT, name, "bob"),
        "blank": IsBlank(C["Mixed"]), "filled": IsBlank(C["Mixed"], True), "is number": IsNumber(C["Mixed"]),
        "either": Either(Equals(name, "bob"), Compare(score, N.GT, 8)),
        "outside": Either(Compare(score, N.LT, 4), Compare(score, N.GT, 7)), "either part": Either(Contains(name, "an"), Contains(name, "cy")),
        "longer than": CompareLength(Words(name, characters=True), N.GT, 2), "fewer words than": CompareLength(Words(C["Notes"]), N.LT, 5),
        "above its average": CompareOwn(score, N.GT, N.AVG), "at most its median": CompareOwn(score, N.LE, N.MEDIAN), "at its highest": CompareOwn(score, N.EQ, N.MAX),
        "in its latest year": CompareOwn(C["Day"], N.EQ, N.MAX, N.GRAIN_YEAR), "in its earliest month": CompareOwn(C["Day"], N.EQ, N.MIN, N.GRAIN_MONTH),
        "both parts": Both(Contains(name, "b"), Contains(name, "o")), "one part without another": Both(Contains(name, "n"), Contains(name, "b", negated=True)),
        "above twice its average": CompareOwn(score, N.GT, N.AVG, factor=2), "at least half its highest": CompareOwn(score, N.GE, N.MAX, factor=0.5),
        "at least twice another column": CompareColumns(score, N.GE, bonus, factor=2), "a deviation above its average": CompareOwn(score, N.GT, N.AVG, deviations=1),
        "a deviation below its average": CompareOwn(score, N.LE, N.AVG, deviations=1),
        "within a percent of its average": CompareOwn(score, N.BETWEEN, N.AVG, within=25),
    }
    conditions["in a part of the day"] = InHours(C["Seen"], start=9, end=17)     # the time of day (2026-12-23)
    conditions["before an hour"] = InHours(C["Seen"], end=9)
    cases = []
    for title, condition in conditions.items():
        cases += [(f"count where {title}", Agg(N.COUNT, None, "t0", (condition,))),
                  (f"list where {title}", Show("t0", (name,), (condition,), listing=True))]
    for title, condition in {"in section": InSection("t1", "steel"), "in section partly": InSection("t1", "conc", partial=True),
                             "on line": OnLine("t1", "subtotal steel")}.items():
        cases += [(f"count where {title}", Agg(N.COUNT, None, "t1", (condition,))),
                  (f"sum where {title}", Agg(N.SUM, amount, "t1", (condition,))),
                  (f"list where {title}", Show("t1", (D["Desk"],), (condition,), listing=True))]
    cases += [
        ("cell on the total line", Show("t1", (amount,), (OnLine("t1", "total"),))),
        ("total by desk and currency", Breakdown(N.SUM, amount, "t1", keys=(D["Desk"],), unit=D["Currency"])),
        ("total by currency", Breakdown(N.SUM, amount, "t1", unit=D["Currency"])),
        ("total by name", Breakdown(N.SUM, score, "t0", keys=(name,))),
        ("average by name and year", Breakdown(N.AVG, score, "t0", keys=(name, C["Year"]))),
        ("count by month", Breakdown(N.COUNT, None, "t0", keys=(C["Day"],), grain=N.GRAIN_MONTH)),
        ("highest by year above 1", Breakdown(N.MAX, score, "t0", keys=(C["Day"],), grain=N.GRAIN_YEAR, where=(Compare(score, N.GT, 1),))),
        ("average stated", Stated(Agg(N.AVG, score, "t0"), places=1)),
        ("total in billions", Stated(Agg(N.SUM, score, "t0"), power=9, places=2)),
        ("cell stated", Stated(Show("t0", (score,), (Equals(name, "bob"),)), places=0)),
        ("median score", Agg(N.MEDIAN, score, "t0")),
        ("deviation of score in 2024", Agg(N.DEVIATION, score, "t0", (in_2024,))),
        ("90th percentile of score", Agg(N.PERCENTILE, score, "t0", level=90)),
        ("lower quartile of bonus in 2024", Agg(N.PERCENTILE, bonus, "t0", (in_2024,), level=25)),
        ("correlation of score and bonus", Agg(N.CORRELATION, score, "t0", also=bonus)),
        ("correlation of score and bonus above 3", Agg(N.CORRELATION, score, "t0", (Compare(score, N.GT, 3),), also=bonus)),
        ("total of score times bonus", Agg(N.SUM, RowArithmetic(score, N.TIMES, bonus), "t0")),
        ("average of score weighted by bonus above 3", Calc(Agg(N.SUM, RowArithmetic(score, N.TIMES, bonus), "t0", (Compare(score, N.GT, 3),)), N.OVER,
                                                          Agg(N.SUM, bonus, "t0", (Compare(score, N.GT, 3), IsNumber(score))))),
        ("longest run above 3", Agg(N.LONGEST_RUN, None, "t0", (Compare(score, N.GT, 3),))),
        ("distinct names", Agg(N.COUNT_DISTINCT, name, "t0")),
        ("lowest score", Agg(N.MIN, score, "t0")),
        ("highest bonus in 2024", Agg(N.MAX, bonus, "t0", (in_2024,))),
        ("total size", Agg(N.SUM, RowArithmetic(bonus, "-", score), "t0", magnitude=True)),
        ("bob's score and bonus", Show("t0", (score, bonus), (Equals(name, "bob"),), across=True)),
        ("bob's score by size", Show("t0", (score,), (Equals(name, "bob"),), magnitude=True)),
        ("names with no score above 5", Show("t0", (name,), (), listing=True, absent=Absent(name, name, (Compare(score, N.GT, 5),)))),
        ("top by size", Rank(N.ENTITY_LINE, "t0", measure=RowArithmetic(bonus, "-", score), shown=(name,), by_size=True)),
        ("top in 2024", Rank(N.ENTITY_LINE, "t0", where=(in_2024,), measure=score, shown=(name, C["Day"]))),
        ("two top groups", Rank(N.ENTITY_GROUP, "t0", key=name, function=N.AVG, measure=score, count=2)),
        ("group by size", Rank(N.ENTITY_GROUP, "t0", key=name, function=N.SUM, measure=RowArithmetic(bonus, "-", score), by_size=True)),
        ("ratio", Calc(Agg(N.SUM, score, "t0"), N.OVER, Agg(N.SUM, bonus, "t0"))),
        ("total and a cell", Calc(Agg(N.SUM, score, "t0", (in_2024,)), N.PLUS, Show("t0", (bonus,), (Equals(name, "di"),)))),
        ("difference by size", Calc(Agg(N.SUM, bonus, "t0"), N.MINUS, Agg(N.SUM, score, "t0"), magnitude=True)),
        ("more or less than 20", Check(N.VERSUS, Agg(N.SUM, score, "t0"), number=20, said=("more", "less"))),
        ("ann above bob, said", Check(N.VERSUS, Show("t0", (score,), (Equals(name, "ann"),)), right=Show("t0", (score,), (Equals(name, "bob"),)),
                                      said=("higher", "lower"))),
        ("any bonus in 2025", Check(N.ANY, Agg(N.SUM, bonus, "t0", (InPeriod(C["Day"], PeriodSpan(P_YEAR, "2025-01-01", "2025-12-31")),)))),
        ("top group is cy", Check(N.IS, Rank(N.ENTITY_GROUP, "t0", key=name, function=N.SUM, measure=score), N.EQ, text="cy")),
        ("show after bob", Show("t0", (score,), (Equals(name, "bob"),), step=N.AFTER)),
        ("show before bob", Show("t0", (score,), (Equals(name, "bob"),), step=N.BEFORE)),
        ("every line in 2024", Show("t0", tuple(C.values()), (in_2024,), listing=True, every=True)),
        ("sum of score minus bonus", Agg(N.SUM, RowArithmetic(score, "-", bonus), "t0")),
        ("sum of score percent of bonus", Agg(N.SUM, PercentOf(score, bonus), "t0")),
        ("sum of size", Agg(N.SUM, Size(RowArithmetic(bonus, "-", score)), "t0")),
        ("average across score and bonus", Agg(N.AVG, Across((score, bonus)), "t0")),
        ("average across cells", Agg(N.AVG, Across((score, bonus)), "t0", cells=True)),
        ("sum of first three", Agg(N.SUM, score, "t0", taken=Taken(N.FIRST, 3))),
        ("count of last three above 5", Agg(N.COUNT, None, "t0", (Compare(score, N.GT, 5),), taken=Taken(N.LAST, 3))),
        ("sum of the three highest scores", Agg(N.SUM, score, "t0", taken=Taken(N.HIGHEST, 3))),
        ("average of the two lowest bonuses above 1", Agg(N.AVG, bonus, "t0", (Compare(score, N.GT, 1),), taken=Taken(N.LOWEST, 2))),
        ("sum of the three highest mixed", Agg(N.SUM, C["Mixed"], "t0", taken=Taken(N.HIGHEST, 3))),
        ("average score of the two latest days", Agg(N.AVG, score, "t0", taken=Taken(N.HIGHEST, 2, C["Day"]))),
        ("total bonus of the two earliest seen above 1", Agg(N.SUM, bonus, "t0", (Compare(score, N.GT, 1),), taken=Taken(N.LOWEST, 2, C["Seen"]))),
        ("highest score of the three lowest bonuses", Agg(N.MAX, score, "t0", taken=Taken(N.LOWEST, 3, bonus))),
        ("top line by score", Rank(N.ENTITY_LINE, "t0", measure=score, shown=(name,))),
        ("two lowest by score", Rank(N.ENTITY_LINE, "t0", N.LOWEST, measure=score, shown=(name,), count=2)),
        ("second highest score", Rank(N.ENTITY_LINE, "t0", measure=score, shown=(name,), nth=2)),
        ("second highest of the scores", Rank(N.ENTITY_LINE, "t0", measure=score, shown=(score,), nth=2)),
        ("latest day", Rank(N.ENTITY_LINE, "t0", measure=DateOf(C["Day"]), shown=(name,))),
        ("days from the first day to the last", Calc(Agg(N.MAX, DateOf(C["Day"]), "t0"), N.MINUS, Agg(N.MIN, DateOf(C["Day"]), "t0"))),
        ("different years of the days", Agg(N.COUNT_DISTINCT, C["Day"], "t0", grain=N.GRAIN_YEAR)),
        ("different months of the days above 3", Agg(N.COUNT_DISTINCT, C["Day"], "t0", (Compare(score, N.GT, 3),), grain=N.GRAIN_MONTH)),
        ("different pairs of name and mixed", Agg(N.COUNT_DISTINCT, name, "t0", also=C["Mixed"])),
        ("pair of name and mixed with most score", Rank(N.ENTITY_GROUP, "t0", key=name, function=N.SUM, measure=score, also=C["Mixed"])),
        ("two pairs of name and year with fewest lines", Rank(N.ENTITY_GROUP, "t0", N.LOWEST, key=name, function=N.COUNT, also=C["Year"], count=2)),
        ("score for each name and year", Breakdown(N.SUM, score, "t0", (name, C["Year"]))),
        ("longest notes", Rank(N.ENTITY_LINE, "t0", measure=Words(C["Notes"]), shown=(name,))),
        ("longest name", Rank(N.ENTITY_LINE, "t0", measure=Words(name, characters=True), shown=(name,))),
        ("average length of a name", Agg(N.AVG, Words(name, characters=True), "t0")),
        ("first line", Rank(N.ENTITY_LINE, "t0", N.LOWEST, measure=LineOrder("t0"), shown=(name,))),
        ("group with most score", Rank(N.ENTITY_GROUP, "t0", key=name, function=N.SUM, measure=score)),
        ("month with most events", Rank(N.ENTITY_GROUP, "t0", key=C["Day"], function=N.COUNT, grain=N.GRAIN_MONTH)),
        ("year with most score", Rank(N.ENTITY_GROUP, "t0", key=C["Day"], function=N.SUM, measure=score, grain=N.GRAIN_YEAR)),
        ("year with highest average score", Rank(N.ENTITY_GROUP, "t0", key=C["Day"], function=N.AVG, measure=score, grain=N.GRAIN_YEAR)),
        ("peer with most", Rank(N.ENTITY_PEER, "t0", peers=(score.position, bonus.position))),
        ("peer with most x", Rank(N.ENTITY_PEER, "t0", peers=(C["Mixed"].position, C["Notes"].position), mark="x")),
        ("any above 8", Check(N.ANY, Agg(N.COUNT, None, "t0", (Compare(score, N.GT, 8),)))),
        ("no above 9", Check(N.NO, Agg(N.COUNT, None, "t0", (Compare(score, N.GT, 9),)))),
        ("every in 2024 above 3", Check(N.EVERY, Agg(N.COUNT, None, "t0", (in_2024, Compare(score, N.GT, 3))), right=Agg(N.COUNT, None, "t0", (in_2024,)))),
        ("total above 20", Check(N.VERSUS, Agg(N.SUM, score, "t0"), N.GT, 20)),
        ("ann's score above bob's", Check(N.VERSUS, Show("t0", (score,), (Equals(name, "ann"),)), N.GT, right=Show("t0", (score,), (Equals(name, "bob"),)))),
        ("top scorer is cy", Check(N.IS, Rank(N.ENTITY_LINE, "t0", measure=score, shown=(name,)), N.EQ, text="cy")),
        ("bob's score is 4", Check(N.IS, Show("t0", (score,), (Equals(name, "bob"),)), N.EQ, 4)),
        ("top score is top bonus", Check(N.SAME, Rank(N.ENTITY_LINE, "t0", measure=score, shown=(name,)), right=Rank(N.ENTITY_LINE, "t0", measure=bonus, shown=(name,)))),
        ("same group", Check(N.SAME, Rank(N.ENTITY_GROUP, "t0", key=name, function=N.SUM, measure=score), right=Rank(N.ENTITY_GROUP, "t0", key=name, function=N.SUM, measure=bonus))),
        ("ann minus bob", Calc(Show("t0", (score,), (Equals(name, "ann"),)), "-", Show("t0", (score,), (Equals(name, "bob"),)))),
        ("total minus total 2024", Calc(Agg(N.SUM, score, "t0"), "-", Agg(N.SUM, score, "t0", (in_2024,)))),
        ("change from bob's score to ann's", Calc(Calc(Show("t0", (score,), (Equals(name, "ann"),)), "-", Show("t0", (score,), (Equals(name, "bob"),))), N.OVER, Show("t0", (score,), (Equals(name, "bob"),)))),
        ("change in the count from 2023 to 2024", Calc(Calc(Agg(N.COUNT, None, "t0", (in_2024,)), "-", Agg(N.COUNT, None, "t0", (Equals(C["Year"], 2023),))), N.OVER, Agg(N.COUNT, None, "t0", (Equals(C["Year"], 2023),)))),
        ("average lines per year", Calc(Agg(N.COUNT, None, "t0", (IsBlank(C["Year"], True),)), N.OVER, Agg(N.COUNT_DISTINCT, C["Year"], "t0"))),
        ("average total score per year", Calc(Agg(N.SUM, score, "t0", (IsBlank(C["Year"], True),)), N.OVER, Agg(N.COUNT_DISTINCT, C["Year"], "t0"))),
        ("currencies on more than one line", Groups("t1", D["Currency"], N.KEPT_REPEATED)),
        ("currencies listed by total above 2", Groups("t1", D["Currency"], N.SUM, (), amount, N.GT, 2, listing=True)),
        ("names by average score above 5", Groups("t0", name, N.AVG, (Compare(bonus, N.LT, 6),), score, N.GT, 5)),
        ("any currency on more than one line", Check(N.ANY, Groups("t1", D["Currency"], N.KEPT_REPEATED))),
        ("no name on more than one line", Check(N.NO, Groups("t0", name, N.KEPT_REPEATED))),
        ("any name totalling above 8", Check(N.ANY, Groups("t0", name, N.SUM, (in_2024,), score, N.GT, 8))),
        ("place of bob by score", Rank(N.ENTITY_LINE, "t0", measure=score, place=Named(name, "bob"))),
        ("place of usd by total", Rank(N.ENTITY_GROUP, "t1", key=D["Currency"], function=N.SUM, measure=amount, place=Named(D["Currency"], "usd"))),
        ("place of eur by count", Rank(N.ENTITY_GROUP, "t1", key=D["Currency"], function=N.COUNT, place=Named(D["Currency"], "eur"))),
        ("weekday with most events", Rank(N.ENTITY_GROUP, "t0", key=C["Day"], function=N.COUNT, grain=N.GRAIN_WEEKDAY)),
        ("score by weekday", Breakdown(N.SUM, score, "t0", keys=(C["Day"],), grain=N.GRAIN_WEEKDAY)),
        ("hour with most events", Rank(N.ENTITY_GROUP, "t0", key=C["Seen"], function=N.COUNT, grain=N.GRAIN_HOUR)),
        ("score by hour", Breakdown(N.SUM, score, "t0", keys=(C["Seen"],), grain=N.GRAIN_HOUR)),
    ]
    from engine.program.language import CompareDays, DaysBetween
    T = {name: Col("t2", _names(catalog, "t2").index(name)) for name in tickets["columns"]}
    apart = DaysBetween(T["Opened"], T["Closed"])
    cases += [("average days from opened to closed", Agg(N.AVG, apart, "t2")),
              ("count where closed more than 5 days after opened", Agg(N.COUNT, None, "t2", (CompareDays(apart, N.GT, 5),))),
              ("list where closed more than 5 days after opened", Show("t2", (T["Ticket"],), (CompareDays(apart, N.GT, 5),), listing=True))]
    from engine.program.language import InPeriod, PeriodSpan
    cases += [("count where opened falls on day 1 of a month", Agg(N.COUNT, None, "t2", (InPeriod(T["Opened"], PeriodSpan("day", monthday=1)),)))]     # a day of any month (2026-12-23)
    # the highest group's figure against the lowest's (language.group_gap, 2026-12-23): each end over the groups' own sheet
    highest, above_3 = Rank(N.ENTITY_GROUP, "t0", key=name, function=N.AVG, measure=score, figure=True), (Compare(score, N.GT, 3),)
    busiest = Rank(N.ENTITY_GROUP, "t0", N.HIGHEST, above_3, key=name, function=N.COUNT, figure=True)
    cases += [("gap between the highest and the lowest average score by name", Calc(highest, N.MINUS, dataclasses.replace(highest, direction=N.LOWEST))),
              ("the busiest name's lines above 3 over the quietest's", Calc(busiest, N.OVER, dataclasses.replace(busiest, direction=N.LOWEST)))]
    # the sheet itself (2026-12-24): its own columns listed, then counted; its blank cells listed, then counted by column
    cases += [("number of columns", Agg(N.COLUMN_COUNT, None, "t0")),
              ("column with the most blank cells", Rank(N.ENTITY_PEER, "t0", blanks=True))]
    return catalog, [events, desks, tickets], cases


def _forms_in(node) -> set[type]:
    """Every form of engine/program/language.py a program holds, at any depth."""
    held = {type(node)} if dataclasses.is_dataclass(node) else set()
    for value in (getattr(node, field.name) for field in dataclasses.fields(node)) if dataclasses.is_dataclass(node) else \
            node if isinstance(node, (tuple, list)) else ():
        held |= _forms_in(value)
    return held


def _census_breaks(views, served, uploads) -> list[str]:
    """What one trail breaks: the dataset suite's contract, every label and header (as the workspace draws it) scanned
    for the engine's words, and each computed column's badge naming the header its sheet shows."""
    from tests.test_datasets import _header, sheet_contract

    broken = list(sheet_contract(served, uploads))
    for view in views:
        heads = [_header(column, badge)[1] for column, badge in zip(view["columns"], view.get("column_provenance") or [{}] * len(view["columns"]))]
        broken += [f"{view['name']}: {word.group(0)!r} in {text!r}" for text in (view["label"] or "", *heads) for word in _ENGINE_WORDS.finditer(str(text))]
        broken += [f"{view['name']}: {head!r} badged as {badge['column']!r}" for head, badge in zip(heads, view.get("column_provenance") or ())
                   if isinstance(badge, dict) and badge.get("kind") == "derived" and badge.get("column") != head]
    return broken


def test_every_program_form_reads_in_the_requests_words() -> None:
    """The census of the program forms' sheets (U1b, 2026-12-16): every condition as a count and as a listing, and every
    program form that reads one, on one table, through the record a decided reading's trail serves and the dataset
    suite's contract, each label and header scanned for the engine's words. Before, 12 of 60 broke: "the line after
    Bob's" showed an empty "anchor 1 total" sheet, "candidate pairs" and "where line > anchor_1"; a line order read
    "where line > line"; a month's group was headed year_month(Day); a peer rank showed the store's `_t0_peers_` and
    "_role = 'record'"; a check of one line's cell read "value_1 = 'cy'" under "1 top results"; a check that one line
    or group tops two rankings read "value_1 = value_2" (and then "Name = Name") over sheets of no column; a Words rank
    headed its count of words "Notes"; two branches' totals shared one badge. Contrast: a trail damaged each way, its
    figure headed by a plan's name, its condition by an anchor's, a melted cell not the upload's, a badge naming another
    figure, a run, a median or a deviation not its sheet's, is refused. The census widened on 2026-12-16 to every form
    of the language (InSection, OnLine, Breakdown, Stated, Absent, the series figures and the run among them) found
    four more: a run headed "value" under "run", a median and a deviation the contract could not recompute, and a cell
    on a "Total" line whose ordering by its label's length was recorded as the line's own order. The forms of
    2026-12-23 (an either, groups kept by their own figure, the place a named line or group holds, a date key by its
    day of the week) read so from the start: a place's lines are "above Bob's, or Bob's own", a day of the week is its
    name on every sheet, and a count of groups is headed apart from each group's count of lines. It fails when a form
    of engine/program/language.py has no case."""
    import typing

    from engine.program import language
    from engine.program.lowering import owed

    catalog, uploads, cases = _census()
    forms = {form for alias in (language.Measure, language.Condition, language.Program) for form in typing.get_args(alias)} | {language.Absent, language.Taken}
    covered = set().union(*(_forms_in(program) for _title, program in cases))
    assert forms <= covered, f"forms with no census case: {sorted(form.__name__ for form in forms - covered)}"
    records = {}
    failures = []
    for title, program in cases:
        record = _trail_record(catalog, program)
        views = record["views"]
        served = {"views": views, "deterministic": {"owed": owed(program, catalog), "kept_whole": record["kept_whole"]}}
        records[title] = (views, served)
        failures += [f"{title}: {line}" for line in _census_breaks(views, served, uploads)]
    assert not failures, failures

    def sheet(title, op, at=0):
        return [view for view in records[title][0] if view["op"] == op][at]

    def heads(view):
        from tests.test_datasets import _header

        return [_header(column, badge)[1] for column, badge in zip(view["columns"], view["column_provenance"])]

    # the observed readings, each now in the request's words
    after = records["show after bob"][0]
    assert [view["op"] for view in after] == ["filter", "filter", "topn"], [(view["op"], view["label"]) for view in after]
    assert after[1]["label"] == "where row position > [row position where Name = 'Bob']", after[1]["label"]
    assert sheet("count where line order", "filter", 1)["label"] == \
        "where row position > [row position where Name = 'Bob'] and (Name is empty or Name != 'Bob')", sheet("count where line order", "filter", 1)["label"]
    assert heads(sheet("month with most events", "group_agg")) == ["month of Day", "number of lines"]
    peers = sheet("peer with most", "filter")
    assert heads(peers) == ["column", "cell"] and peers["label"] == "where (column = 'Score' or column = 'Bonus') and cell is a number", peers
    assert records["top scorer is cy"][0][-1]["columns"] == ["Name = 'Cy'"], records["top scorer is cy"][0][-1]
    assert records["bob's score is 4"][0][-1]["columns"] == ["Score = 4"], records["bob's score is 4"][0][-1]
    assert records["same group"][0][-1]["columns"] == ["[Name with the highest SUM(Score)] = [Name with the highest SUM(Bonus)]"]
    assert records["top score is top bonus"][0][-1]["columns"] == ["[row position with the highest Score] = [row position with the highest Bonus]"]
    assert heads(sheet("top score is top bonus", "topn")) == ["row position"] and sheet("top score is top bonus", "topn")["rows"] == [[3]]
    assert heads(sheet("longest notes", "topn")) == ["Name", "number of words of Notes"]
    # a text's length is headed as the figure it is, never by its column's name alone (2026-12-23)
    assert heads(sheet("longest name", "topn")) == ["Name", "number of characters of Name"], heads(sheet("longest name", "topn"))
    assert sheet("count where longer than", "filter")["label"] == "where number of characters of Name > 2" and sheet("count where longer than", "filter")["lines"] == 2, "Ann and Bob"
    assert sheet("count where fewer words than", "filter")["label"] == "where number of words of Notes < 5" and sheet("count where fewer words than", "filter")["lines"] == 1, "Bob's short one"
    assert [badge["column"] for badge in sheet("same group", "group_agg", 1)["column_provenance"]][1] == "SUM(Bonus)"
    assert sheet("count where either", "filter")["label"] == "where (Name = 'Bob' or Score > 8)"
    assert sheet("count where outside", "filter")["label"] == "where (Score < 4 or Score > 7)" and sheet("count where outside", "filter")["lines"] == 2, "Cy's 9 and Di's 2"
    assert sheet("count where not contains", "filter")["label"] == "where Name does not contain 'o'" and sheet("count where not contains", "filter")["lines"] == 3, "Ann, Cy, Di"
    assert sheet("count where not starts", "filter")["label"] == "where Name does not start with 'b'" and sheet("count where not starts", "filter")["lines"] == 3
    assert sheet("count where either part", "filter")["lines"] == 2, "Ann and Cy"
    # a place asked of the column's own number: its different numbers on a sheet, then the one at that place
    different = records["second highest of the scores"][0]
    assert [(view["op"], view["label"]) for view in different] == [("group_agg", "each Score once"), ("topn", "top results")] and different[0]["lines"] == 5 and different[1]["rows"] == [[7]], different
    # a change as a share of where it started: each of its two figures on its own sheets once, then the calculation
    # that reads where it started twice
    change = records["change from bob's score to ann's"][0]
    assert [(view["op"], view["label"]) for view in change] == [("filter", "where Name = 'Ann'"), ("filter", "where Name = 'Bob'"), ("cross", "beside Score where Name = 'Bob'"),
                                                                ("convert", "calculated"), ("select", "result")], change
    assert heads(change[3])[-1] == "([Score where Name = 'Ann'] - [Score where Name = 'Bob']) / [Score where Name = 'Bob']" and change[-1]["rows"] == [[0.75]], "7 less 4, over 4"
    counted = records["change in the count from 2023 to 2024"][0]
    assert [view["op"] for view in counted].count("filter") == 2 and counted[-1]["rows"] == [[2]], "three lines of 2024 against the one of 2023"
    # one average over a key's groups: the lines' total, the number of different keys, and one over the other
    per = records["average total score per year"][0]
    assert [(view["op"], view["label"]) for view in per] == [("group_agg", "total"), ("group_agg", "count"), ("cross", "beside COUNT(DISTINCT Year)"), ("convert", "calculated"), ("select", "result")], per
    assert heads(per[3]) == ["SUM(Score)", "COUNT(DISTINCT Year)", "[SUM(Score)] / [COUNT(DISTINCT Year)]"] and per[-1]["rows"] == [["5.6"]], "28 over the five years"
    assert records["average lines per year"][0][-1]["rows"] == [[1]], "five lines of five years"
    # the days between a date column's two ends: each day on a sheet of its own, the two side by side, then the days
    # from the one to the other
    days = records["days from the first day to the last"][0]
    assert [(view["op"], view["label"]) for view in days] == [("group_agg", "lowest"), ("group_agg", "highest"), ("cross", "beside MAX(Day)"), ("convert", "calculated"),
                                                              ("select", "result")], days
    assert heads(days[3]) == ["MIN(Day)", "MAX(Day)", "days from [MIN(Day)] to [MAX(Day)]"] and days[-1]["rows"] == [[435]], "2024-01-05 to 2025-03-15, a leap day inside"
    # a date column's different years: each line's year a column of its own, headed as a grouping's key is, then the
    # count of the different ones; its months the same, of the lines a condition keeps
    covered = records["different years of the days"][0]
    assert [(view["op"], view["label"]) for view in covered] == [("convert", "calculated"), ("group_agg", "count")], covered
    assert heads(covered[0])[-1] == "year of Day" and heads(covered[1]) == ["COUNT(DISTINCT year of Day)"] and covered[1]["rows"] == [[2]], "2024 and 2025"
    months = records["different months of the days above 3"][0]
    assert [view["op"] for view in months] == ["filter", "convert", "group_agg"] and heads(months[1])[-1] == "month of Day" and months[2]["rows"] == [[3]], "2024-01, 2024-02 and 2025-03"
    # a column against its own figure: the figure on a sheet of its own, beside every line, then the lines it keeps
    own = records["count where above its average"][0]
    assert [(view["op"], view["label"]) for view in own] == [("group_agg", "average"), ("cross", "beside AVERAGE(Score)"), ("filter", "where Score > [AVERAGE(Score)]"), ("group_agg", "count")], own
    assert own[0]["rows"] == [["5.6"]] and own[2]["lines"] == 3 and own[3]["rows"] == [[3]], "Ann's 7, Cy's 9 and Bo's 6 stand above 5.6"
    assert sheet("count where at most its median", "filter")["label"] == "where Score <= [MEDIAN(Score)]" and sheet("count where at most its median", "filter")["lines"] == 3, "Bob's 4, Di's 2 and Bo's 6"
    # a date column's lines in its latest year: the year a column of its own, the latest of them on a sheet, beside
    # every line, then the lines of that year; its earliest month the same
    latest = records["count where in its latest year"][0]
    assert [(view["op"], view["label"]) for view in latest] == [("convert", "calculated"), ("group_agg", "highest"), ("cross", "beside MAX(year of Day)"),
                                                                ("filter", "where year of Day = [MAX(year of Day)]"), ("group_agg", "count")], latest
    assert heads(latest[0])[-1] == "year of Day" and latest[1]["rows"] == [[2025]] and latest[3]["lines"] == 2 and latest[4]["rows"] == [[2]], "Di's and Bo's days are in 2025"
    assert sheet("count where in its earliest month", "filter")["label"] == "where month of Day = [MIN(month of Day)]" and sheet("count where in its earliest month", "filter")["lines"] == 1, "Ann's, in January 2024"
    assert sheet("list where at its highest", "filter")["label"] == "where Score = [MAX(Score)] and Name is not empty" and sheet("list where at its highest", "sort")["rows"] == [["Cy"]]
    place = records["place of bob by score"][0]
    assert [view["op"] for view in place] == ["filter", "cross", "filter", "group_agg"], [(view["op"], view["label"]) for view in place]
    assert place[2]["label"] == "where Score is a number and (Score > [Score where Score is a number and Name = 'Bob'] or Name = 'Bob')", place[2]["label"]
    assert place[2]["lines"] == 4 and place[3]["rows"] == [[4]], "Cy, Ann and Bo stand before Bob, and Bob's own line: fourth"
    assert sheet("place of usd by total", "filter", 2)["label"] == "where [SUM(Amount)] > [SUM(Amount) where Currency = 'USD'] or Currency = 'USD'"
    repeated = records["currencies on more than one line"][0]
    assert [(view["op"], view["label"]) for view in repeated] == [("filter", "where Currency is not empty"), ("group_agg", "count"),
                                                                  ("filter", "where [number of lines] > 1"), ("group_agg", "count")], repeated
    assert heads(repeated[1]) == ["Currency", "number of lines"] and repeated[1]["rows"] == [["EUR", 1], ["USD", 3]]
    assert heads(repeated[3]) == ["COUNT(DISTINCT Currency)"] and repeated[3]["rows"] == [[1]], "the groups counted by their key, apart from each group's lines"
    # a yes or no of any or none over the kept groups: the same sheets, then the count held against zero
    some = records["any currency on more than one line"][0]
    assert [(view["op"], view["label"]) for view in some[:4]] == [(view["op"], view["label"]) for view in repeated], some
    assert some[-1]["columns"] == ["[COUNT(DISTINCT Currency)] > 0"] and some[-1]["rows"] == [[1]], some[-1]
    none = records["no name on more than one line"][0]
    assert sheet("no name on more than one line", "filter")["lines"] == 0 and none[-1]["columns"] == ["[COUNT(DISTINCT Name)] = 0"] and none[-1]["rows"] == [[1]], none
    assert sheet("any name totalling above 8", "filter", 1)["label"] == "where [SUM(Score)] > 8" and records["any name totalling above 8"][0][-1]["rows"] == [[1]]
    days = sheet("weekday with most events", "group_agg")
    assert heads(days) == ["day of the week of Day", "number of lines"] and days["rows"] == [["Tuesday", 1], ["Friday", 1], ["Saturday", 3]], days
    assert sheet("weekday with most events", "topn")["rows"] == [["Saturday", 3]]
    assert sheet("score by weekday", "sort")["rows"] == [["Tuesday", 9], ["Friday", 7], ["Saturday", 12]], "the days in a week's order, not the alphabet's"
    # a percentile and a correlation: one sheet of the figure, headed with both its arguments as a spreadsheet writes
    # them, below the filtered sheet where a condition keeps lines
    ninetieth = records["90th percentile of score"][0]
    assert [(view["op"], view["label"]) for view in ninetieth] == [("group_agg", "percentile")] and heads(ninetieth[0]) == ["PERCENTILE(Score, 0.9)"], ninetieth
    assert ninetieth[0]["rows"] == [["8.2"]], "2 4 6 7 9: position 3.6, the 7 and 0.6 of the step to 9"
    quartile = records["lower quartile of bonus in 2024"][0]
    assert [view["op"] for view in quartile] == ["filter", "group_agg"] and heads(quartile[1]) == ["PERCENTILE(Bonus, 0.25)"] and quartile[1]["rows"] == [[1.5]], "1 2 5 in 2024: position 0.5"
    related = records["correlation of score and bonus"][0]
    assert [(view["op"], view["label"]) for view in related] == [("group_agg", "correlation")] and heads(related[0]) == ["CORREL(Score, Bonus)"], related
    assert abs(float(related[0]["rows"][0][0]) + 141 / (146 * 166) ** 0.5) < 1e-12, "5 x 95 - 28 x 22 = -141 over the root of the spreads 146 and 166: Bonus falls as Score rises"
    above = records["correlation of score and bonus above 3"][0]
    assert [(view["op"], view["label"]) for view in above] == [("filter", "where Score > 3"), ("group_agg", "correlation")], above
    assert abs(float(above[1]["rows"][0][0]) + 48 / (52 * 68) ** 0.5) < 1e-12, "Di's line dropped: 4 x 79 - 26 x 14 = -48 over the root of 52 x 68"
    # the checks can fail: each damage is refused
    views, served = records["bob's score is 4"]
    views[-1]["columns"] = ["value_1 = 4"]
    assert any("a plan's own name" in line for line in _census_breaks(views, served, uploads))
    views, served = records["show after bob"]
    views[1]["label"] = "where line > anchor_1"
    assert any("'anchor'" in line for line in _census_breaks(views, served, uploads))
    views, served = records["peer with most"]
    views[0]["rows"][0][1] = 99
    assert any("99 is no cell of 'events''s 'Score'" in line for line in _census_breaks(views, served, uploads)), _census_breaks(views, served, uploads)
    run = records["longest run above 3"][0][-1]
    assert run["label"] == "longest run" and heads(run) == ["most lines in a row where Score > 3"] and run["rows"] == [[3]], run
    assert heads(sheet("count by month", "group_agg")) == ["month of Day", "number of lines"]
    views, served = records["same group"]
    views[2]["column_provenance"][1]["column"] = "SUM(Score)"
    assert any("badged as 'SUM(Score)'" in line for line in _census_breaks(views, served, uploads))
    # a percentile read as its column's highest number (9 for 8.2, 5 for 1.5) and a correlation with its sign lost, or
    # stated as another figure (-0.9 for -0.807), among them
    for title, figure in (("longest run above 3", 2), ("median score", 7), ("deviation of score in 2024", 4), ("90th percentile of score", 9),
                          ("lower quartile of bonus in 2024", 5), ("correlation of score and bonus", "0.90570891117810233637"),
                          ("correlation of score and bonus above 3", "-0.9")):
        views, served = records[title]
        views[-1]["rows"] = [[figure]]
        assert _census_breaks(views, served, uploads), f"{title}: a figure of {figure} passed"
    views, served = records["highest by year above 1"]
    served["deterministic"]["kept_whole"] = []
    assert any("keeps lines by 1 conditions" in line for line in _census_breaks(views, served, uploads))
    views, served = records["weekday with most events"]
    views[0]["rows"][2][0] = "Sunday"     # March 1 and 15 of 2025 and February 10 of 2024 are Saturdays
    assert any("is no group" in line for line in _census_breaks(views, served, uploads)), _census_breaks(views, served, uploads)
    views, served = records["score by weekday"]
    views[-1]["rows"].reverse()
    assert any("against its order" in line for line in _census_breaks(views, served, uploads)), _census_breaks(views, served, uploads)
    for title, figure in (("place of bob by score", 2), ("place of usd by total", 2), ("currencies on more than one line", 2), ("names by average score above 5", 3)):
        views, served = records[title]
        views[-1]["rows"] = [[figure]]
        assert _census_breaks(views, served, uploads), f"{title}: a figure of {figure} passed"
    # a total of a text's lengths and a filter by one are recounted from the column the sheet shows: a wrong average,
    # and a line kept whose name is no longer than the number, are refused
    views, served = records["average length of a name"]
    assert views[-1]["rows"] == [["2.4"]], views[-1]["rows"]      # Ann 3, Bob 3, Cy 2, Di 2, Bo 2
    views[-1]["rows"] = [["3"]]
    assert any("reads 3" in line for line in _census_breaks(views, served, uploads)), _census_breaks(views, served, uploads)
    # a figure of the column's own that is not its average, and a line kept below it, are refused
    views, served = records["count where above its average"]
    views[0]["rows"] = [["4"]]
    assert _census_breaks(views, served, uploads), "an average of 4 passed for 5.6"
    views, served = records["count where at most its median"]
    views[-1]["rows"] = [[4]]
    assert _census_breaks(views, served, uploads), "a count of 4 passed for the 3 lines at most the median"
    # a change whose share is not its two figures' own, and an average over groups that miscounts them, are refused
    views, served = records["change from bob's score to ann's"]
    views[-1]["rows"] = [[1.75]]
    assert _census_breaks(views, served, uploads), "a change of 1.75 passed for 7 against 4"
    views, served = records["average total score per year"]
    views[1]["rows"] = [[4]]
    assert _census_breaks(views, served, uploads), "four years passed for the sheet's five"
    views, served = records["days from the first day to the last"]
    views[-1]["rows"] = [[436]]
    assert _census_breaks(views, served, uploads), "436 days passed for the 435 between the two days"
    views, served = records["different years of the days"]
    views[1]["rows"] = [[3]]
    assert _census_breaks(views, served, uploads), "three years passed for the sheet's two"
    views, served = records["count where in its latest year"]
    views[1]["rows"] = [[2024]]
    assert _census_breaks(views, served, uploads), "2024 passed for the latest year of days that reach 2025"
    # the pairs two columns make: the lines that hold both, each pair with its lines, then the pairs counted; ranked, the
    # pairs with their figure and the top one, both cells shown
    counted = records["different pairs of name and mixed"][0]
    assert [(view["op"], view["label"]) for view in counted] == [("filter", "where Name is not empty and Mixed is not empty"), ("group_agg", "count"), ("group_agg", "count")], counted
    assert heads(counted[1]) == ["Name", "Mixed", "number of lines"] and counted[1]["lines"] == 4 and counted[2]["rows"] == [[4]], "Cy's line has no Mixed cell"
    ranked = records["pair of name and mixed with most score"][0]
    assert [view["op"] for view in ranked] == ["filter", "group_agg", "topn"] and heads(ranked[-1]) == ["Name", "Mixed", "SUM(Score)"] and ranked[-1]["rows"] == [["Ann", "12", 7]], ranked[-1]
    assert sheet("two pairs of name and year with fewest lines", "topn")["rows"] == [["Ann", "2019", 1], ["Bo", "2023", 1]], "five pairs of one line: the first two by Name"
    assert heads(sheet("score for each name and year", "sort")) == ["Name", "Year", "SUM(Score)"] and sheet("score for each name and year", "sort")["lines"] == 5
    views, served = records["different pairs of name and mixed"]
    views[-1]["rows"] = [[5]]
    assert _census_breaks(views, served, uploads), "five pairs passed for the sheet's four"
    views, served = records["pair of name and mixed with most score"]
    views[-1]["rows"] = [["Bo", "x", 6]]
    assert _census_breaks(views, served, uploads), "Bo's pair passed for the top one"
    views, served = records["count where longer than"]
    kept = views[0]["rows"]
    assert [row[0] for row in kept] == ["Ann", "Bob"], kept
    kept[1] = next(list(row) for row in records["count where compare"][0][0]["rows"] if row[0] == "Cy")     # the upload's own line, of two letters
    assert any("not the lines of" in line for line in _census_breaks(views, served, uploads)), _census_breaks(views, served, uploads)
    print(f"  PASS  all {len(cases)} program forms read in the request's words, and the census refuses a trail damaged each way")


def test_a_shares_two_totals_are_headed_apart_and_its_ratio_names_them() -> None:
    """A share crosses two totals onto one sheet: "What share of the total amount comes from Paris?" showed Paris's
    total and the whole's both headed "SUM(Amount)" once the cross carried its inputs' headers (the dataset suite,
    2026-12-15), and the ratio was headed `value_1 / value_2` since shares shipped. Each total a cross heads alike is
    headed by the conditions its lines were kept by that the other's were not, and the ratio names each figure by its
    header in brackets. Contrast: a count share reads "number of lines" on both sides, apart the same way."""
    from engine.program.language import Agg, Calc, Col, Equals
    from engine.program.lowering import owed
    from engine.program.names import COUNT, OVER, SUM
    from tests.test_datasets import sheet_contract

    _key, _plain, _connected_key, connected = _connected()
    catalog = connected.catalog
    for program, figure in ((Calc(Agg(SUM, Col("t0", 2), "t0", (Equals(Col("t0", 1), "paris"),)), OVER, Agg(SUM, Col("t0", 2), "t0")),
                             ("SUM(Amount) where City = 'Paris'", "SUM(Amount)")),
                            (Calc(Agg(COUNT, None, "t0", (Equals(Col("t0", 1), "lyon"),)), OVER, Agg(COUNT, None, "t0")),
                             ("number of lines where City = 'Lyon'", "number of lines"))):
        views = _trail_record(catalog, program)["views"]
        crossed = next(view for view in views if view["op"] == "cross")
        assert crossed["columns"] == list(figure), crossed["columns"]
        calculated = next(view for view in views if view["op"] == "convert")
        assert calculated["columns"] == [*figure, f"[{figure[0]}] / [{figure[1]}]"], calculated["columns"]
        served = {"views": views, "deterministic": {"owed": owed(program, catalog)}}
        assert sheet_contract(served, [ORDERS, CUSTOMERS]) == [], sheet_contract(served, [ORDERS, CUSTOMERS])
    print("  PASS  a share's two totals are headed apart and its ratio names them, never `value_1 / value_2`")


def test_a_served_total_is_recomputed_by_what_its_column_computes() -> None:
    """The Result heads a total by the answer's words ("total amount"), and the contract read a total's function and
    column from its header: every served total went unrecomputed ("not made", 60 on the demos), and a total of 999 over
    amounts summing to far less passed, held only by a demo's expected value, which a real workbook does not have (the
    Accuracy review, 2026-12-15). The output sheet keeps what each column computes as its sheet heads it
    (overlay_result, ``sheet_columns``), and the contract recomputes the Result by it. Contrast: a count."""
    from copy import deepcopy

    from engine.deterministic.service import overlay_result
    from engine.program.language import Agg, Col
    from engine.program.lowering import owed
    from engine.program.names import COUNT, SUM
    from tests.test_datasets import sheet_contract

    _key, _plain, _connected_key, connected = _connected()
    catalog = connected.catalog
    for program, words in ((Agg(SUM, Col("t0", 2), "t0"), "total amount"), (Agg(COUNT, None, "t0", ()), "number of orders")):
        record = _trail_record(catalog, program)
        output = next(view for view in record["views"] if view.get("is_output"))
        assert output["op"] == "group_agg", output
        headed, figure = list(output["columns"]), output["rows"][0][0]

        def served(value):
            response = deepcopy(record)
            overlay_result(response, [words], [[value]])
            return {"views": response["views"], "deterministic": {"owed": owed(program, catalog)}}

        right = served(figure)
        result = next(view for view in right["views"] if view.get("is_output"))
        assert result["columns"] == [words] and result["sheet_columns"] == headed, result
        assert sheet_contract(right, [ORDERS, CUSTOMERS]) == [], sheet_contract(right, [ORDERS, CUSTOMERS])
        broken = sheet_contract(served(999), [ORDERS, CUSTOMERS])
        assert any("reads 999" in line for line in broken), f"a served total of 999 passed: {broken}"
    print("  PASS  a served total headed by the answer's words is recomputed by what its column computes")


def test_a_count_of_groups_and_a_day_of_the_week_read_alike_on_every_sheet_once_served() -> None:
    """The Result heads its figure by the answer's words, and every sheet that heads the same figure follows it
    (overlay_result). A place among groups ranked by their count of lines counted the groups as lines, so both counts
    were headed "number of lines" and the Result's "rank" headed each group's own count: "Currency | rank" over EUR 1,
    USD 3. A weekday's group sheet showed 6 where the Result said Saturday. Built on 2026-12-23 before either was
    served: the groups are counted by their key (lowering._groups_counted), a day of the week is named on every sheet
    (service.displayed), and the contract recomputes both. Contrast: a damaged rank, and a day named wrong, are
    refused."""
    from copy import deepcopy

    from engine.program.lowering import owed
    from tests.test_datasets import _header, sheet_contract

    catalog, uploads, cases = _census()
    programs = dict(cases)

    def heads(view):
        return [_header(column, badge)[1] for column, badge in zip(view["columns"], view.get("column_provenance") or [{}] * len(view["columns"]))]

    def served(record, program):
        return {"views": record["views"], "deterministic": {"owed": owed(program, catalog), "kept_whole": record["kept_whole"]}}

    for title, result, figure in (("place of eur by count", ["rank"], [[2]]), ("place of usd by total", ["rank"], [[1]]), ("place of bob by score", ["rank"], [[4]]),
                                  ("currencies on more than one line", ["number of different Currency"], [[1]]),
                                  ("names by average score above 5", ["number of different Name"], [[2]]),
                                  ("weekday with most events", ["day of the week of Day", "number of lines"], [["Saturday", 3]]),
                                  ("score by weekday", ["day of the week of Day", "total Score"], [["Tuesday", 9], ["Friday", 7], ["Saturday", 12]])):
        program = programs[title]
        record = _served_record(catalog, program)
        output = next(view for view in record["views"] if view.get("is_output"))
        assert output["columns"] == result and output["rows"] == figure, (title, output["columns"], output["rows"])
        assert sheet_contract(served(record, program), uploads) == [], (title, sheet_contract(served(record, program), uploads))
        for view in record["views"]:
            if view is not output and "weekday" not in title:
                assert not set(heads(view)) & set(result), f"{title}: {view['name']} is headed {heads(view)}, the Result's own name"
        if "weekday" in title:
            grouped = next(view for view in record["views"] if view["op"] == "group_agg")
            assert [row[0] for row in grouped["rows"]] == ["Tuesday", "Friday", "Saturday"], grouped["rows"]
    groups = next(view for view in _served_record(catalog, programs["place of eur by count"])["views"] if view["op"] == "group_agg")
    assert heads(groups) == ["Currency", "number of lines"] and groups["rows"] == [["EUR", 1], ["USD", 3]], groups
    # the checks can fail
    program = programs["place of eur by count"]
    record = _served_record(catalog, program)
    wrong = deepcopy(record)
    next(view for view in wrong["views"] if view.get("is_output"))["rows"] = [[1]]
    assert sheet_contract(served(wrong, program), uploads), "a rank of 1 where two groups are counted passed"
    program = programs["weekday with most events"]
    record = _served_record(catalog, program)
    wrong = deepcopy(record)
    next(view for view in wrong["views"] if view.get("is_output"))["rows"] = [["Friday", 3]]
    assert sheet_contract(served(wrong, program), uploads), "Friday's 1 line served as the top day with 3 passed"
    print("  PASS  a count of groups, a place and a day of the week read alike on every sheet once the Result is overlaid")


def test_a_percentile_and_a_correlation_are_headed_by_the_answers_words_once_served() -> None:
    """The Result heads a percentile and a correlation by the answer's words ("90th percentile Score", "correlation
    Score and Bonus") over the sheet's own head, which writes each with both its arguments as a spreadsheet does
    ("PERCENTILE(Score, 0.9)", "CORREL(Score, Bonus)": engine/deterministic/service.py _formulas), and the contract
    recomputes each from the sheet it reads: a percentile by its position among the column's numbers in their order, a
    correlation over the lines holding both numbers. Built on 2026-12-23 with the two forms: a contract that could not
    read a head of two arguments named no figure of it ("no record of what 'PERCENTILE(Score, 0.9)' computes").
    Contrast: a Result showing another figure (the column's highest, the median; the correlation with its sign lost),
    headed by another percent, or by another figure's word, is refused."""
    from copy import deepcopy

    from engine.program.lowering import owed
    from tests.test_datasets import CHECKED, sheet_contract

    catalog, uploads, cases = _census()
    programs = dict(cases)

    def served(record, program):
        return {"views": record["views"], "deterministic": {"owed": owed(program, catalog), "kept_whole": record["kept_whole"]}}

    def damaged(record, **changes):
        wrong = deepcopy(record)
        next(view for view in wrong["views"] if view.get("is_output")).update(changes)
        return wrong

    for title, result, computed, figure, others, misheaded in (
            ("90th percentile of score", ["90th percentile Score"], ["PERCENTILE(Score, 0.9)"], 8.2, (9, 6), ("75th percentile Score", "median Score", "percentile Score")),
            ("lower quartile of bonus in 2024", ["25th percentile Bonus"], ["PERCENTILE(Bonus, 0.25)"], 1.5, (5, 0.25), ("75th percentile Bonus", "average Bonus")),
            ("correlation of score and bonus", ["correlation Score and Bonus"], ["CORREL(Score, Bonus)"], -141 / (146 * 166) ** 0.5, ("0.90570891117810233637", "-0.5"),
             ("average Score and Bonus", "number of different Score and Bonus")),
            ("correlation of score and bonus above 3", ["correlation Score and Bonus"], ["CORREL(Score, Bonus)"], -48 / (52 * 68) ** 0.5, ("-0.90570891117810233637",),
             ("total Score",))):
        program = programs[title]
        record = _served_record(catalog, program)
        output = next(view for view in record["views"] if view.get("is_output"))
        assert output["columns"] == result and output["sheet_columns"] == computed, (title, output["columns"], output.get("sheet_columns"))
        assert len(output["rows"]) == 1 and abs(float(output["rows"][0][0]) - figure) < 1e-12, (title, output["rows"])
        CHECKED.clear()
        assert sheet_contract(served(record, program), uploads) == [], (title, sheet_contract(served(record, program), uploads))
        assert CHECKED["totals recomputed"] == 1, f"{title}: the figure was not recomputed: {dict(CHECKED)}"
        for other in others:
            broken = sheet_contract(served(damaged(record, rows=[[other]]), program), uploads)
            assert any(f"reads {other}" in line for line in broken), f"{title}: a figure of {other} passed: {broken}"
        for words in misheaded:
            broken = sheet_contract(served(damaged(record, columns=[words]), program), uploads)
            assert any(f"{words!r} heads {computed[0]!r}" in line for line in broken), f"{title}: a Result headed {words!r} passed: {broken}"
    print("  PASS  a percentile and a correlation are headed by the answer's words over the sheet's own head, and recomputed from the sheet they read")


def test_a_line_picked_by_its_label_is_a_filtered_sheet_the_total_reads() -> None:
    """A reading may pick a line by its own label (OnLine): "how many transfers in Canada?" was read as the line
    labelled Toronto General Hospital's. Its filtered sheet keeps 1 of 6 lines, and it was hidden as a condition on the
    store's own column, so the total of 8 read as the upload's whole, which sums to 61 (the served dataset suite,
    2026-12-15). Only a line's role is the store's; a label is the reading's, and its sheet is shown and labelled.
    Contrast: a role condition alone on a sheet of records drops nothing and is not shown."""
    from engine.program.language import Agg, Col, OnLine
    from engine.program.lowering import owed
    from engine.program.names import SUM
    from tests.test_datasets import sheet_contract

    _key, _plain, _connected_key, connected = _connected()
    catalog = connected.catalog
    program = Agg(SUM, Col("t0", 2), "t0", (OnLine("t0", "bob"),))
    views = _trail_record(catalog, program)["views"]
    filtered = next((view for view in views if view["op"] == "filter"), None)
    assert filtered is not None, [(view["name"], view["op"]) for view in views]
    assert filtered["lines"] == 1 and "line label" in filtered["label"] and "bob" in filtered["label"].lower(), filtered
    total = next(view for view in views if view.get("is_output"))
    assert total["inputs"] == [filtered["name"]], (total["inputs"], filtered["name"])
    served = {"views": views, "deterministic": {"owed": owed(program, catalog)}}
    assert sheet_contract(served, [ORDERS, CUSTOMERS]) == [], sheet_contract(served, [ORDERS, CUSTOMERS])
    plain = _trail_record(catalog, Agg(SUM, Col("t0", 2), "t0", ()))["views"]
    assert not any(view["op"] == "filter" for view in plain), [(view["name"], view["op"], view.get("label")) for view in plain]
    print("  PASS  a line picked by its label is a filtered sheet the total reads, never hidden as the store's")


def test_a_ranked_answers_sheets_name_what_they_show_and_its_output_is_the_result() -> None:
    """"which bank has the most deposits in Europe?" showed a result sheet of `tied_line`, `shown_0` and `value`, and an
    output sheet of the same that the Result [['UBS', 900]] did not match. A sheet heads a column it carries by the
    column's header, a line's own store column (its order among ties) is not shown, and the output sheet is the
    Result (engine/deterministic/service.py overlay_result). Contrast: a calculation's own figure, which no store
    column holds, is headed by its formula, never `aggregate_operand_1`."""
    from engine.deterministic.service import overlay_result
    from engine.program.language import Col, Rank
    from engine.program.names import ENTITY_LINE, HIGHEST

    _key, _plain, _connected_key, connected = _connected()
    catalog = connected.catalog
    record = _trail_record(catalog, Rank(ENTITY_LINE, "t0", HIGHEST, (), Col("t0", 2), (Col("t0", 0),)))
    shown = [(view["name"], view["columns"]) for view in record["views"]]
    assert all("tied_line" not in columns and not any(str(column).startswith("shown_") for column in columns) for _name, columns in shown), shown
    output = next(view for view in record["views"] if view["is_output"])
    assert "Customer" in output["columns"], shown
    overlay_result(record, ["Customer", "Amount"], [["Di", 3000]])
    output = next(view for view in record["views"] if view["is_output"])
    assert output["columns"] == ["Customer", "Amount"] and output["rows"] == [["Di", 3000]] and "column_provenance" not in output, output
    print("  PASS  a ranked answer's sheets head what they carry, hide a tie's order, and its output sheet is the Result")


def test_connecting_reads_only_the_columns_a_link_adds() -> None:
    """connect adds columns to its own copy of a linked table and reads only the columns it adds: a deep copy of the
    table and a second reading of all its columns took 10 of connect's 13 s on the 2 MB childcare sheet (fresh dev
    FD-0335, 2026-12-12). Every reading equals one made afresh; the workbook's own lines, columns and readings are
    unchanged, its readings and cells shared, never read again."""
    _key, plain, _connected_key, connected = _connected()
    own, joined = plain.catalog.table("t0"), connected.catalog.table("t0")
    columns = len(own.columns)
    assert len(joined.columns) > columns, _names(connected.catalog)
    readings = ("texts", "written", "folds", "numbers", "days")
    for name in readings:
        for position in range(columns):
            assert getattr(joined, name)[position] is getattr(own, name)[position], f"{name} of column {position} read again"
    fresh = CatalogTable(joined.id, joined.table, joined.kind, joined.adds_twice, joined.knowledgebase)
    for name in readings:
        assert getattr(fresh, name) == getattr(joined, name), name
    assert fresh.durations == joined.durations and [line.row for line in fresh.lines] == [line.row for line in joined.lines]
    assert all(cell is joined.lines[i].cells[position] for i, line in enumerate(own.lines) for position, cell in line.cells.items())
    assert all(max(line.cells, default=-1) < columns for line in own.lines), "the workbook's own lines are never changed"
    assert _names(plain.catalog) == ["Customer", "City", "Amount", "Currency"], "nor its columns"
    # Contrast: a reading of other lines is refused, never taken for this table's
    try:
        CatalogTable(own.id, dataclasses.replace(own.table, lines=own.table.lines[1:]), own.kind, read=own)
    except ValueError:
        pass
    else:
        raise AssertionError("a reading of another table's lines was taken")
    print("  PASS  connecting reads only the columns a link adds")


def test_every_column_an_answer_leaves_lines_out_of_is_counted_whatever_its_order() -> None:
    """``unmatched`` returned the first column that left a line out, and ``converted`` read only that one: a breakdown
    by a country one city reached nothing on hid the two amounts no rate reached, and its conversion was certified
    whole ("France 225", status satisfied: the 2026-12-15 review, W3). The class: every pair of kinds that can leave
    lines out together (a place and a conversion, an entity and a conversion, two conversions), each with the sheet's
    columns as written and reversed, each as a total and as a breakdown. Each column is counted with its own lines,
    the lines left out are counted once, and the conversion is partial exactly when one of its own columns left out
    a line the answer reads."""
    from unittest.mock import patch

    import tests.test_connected as here
    from engine.program.connected import CONVERTED, unmatched
    from engine.program.language import Agg, Breakdown, Calc, Col, Compare, NotEquals
    from engine.program.names import GT, MINUS, SUM
    from engine.program.execute import prepare
    from engine.program.store import RequestTables
    from engine.tables import converted

    written = ["Customer", "City", "Amount", "Currency", "Fee"]
    lines = [["Ann", "Paris", "100", "EUR", "1"], ["Bob", "Lyon", "50", "EUR", "2"], ["Cy", "Tokyo", "2000", "JPY", "30"],
             ["Di", "Osaka", "3000", "JPY", "40"], ["Ed", "Atlantis", "10", "EUR", "5"]]
    banks = mapping_name("orders", "Customer", "bank", "qid")
    spec = {"specification": "currency", "operation": "convert", "target": "CAD"}

    def connect(order, pair):
        at = {name: order.index(name) for name in order}
        orders = {"name": "orders", "columns": order, "rows": [[line[written.index(name)] for name in order] for line in lines]}
        measures = (at["Amount"], at["Fee"]) if pair == "two conversions" else (at["Amount"],)
        money = MoneyLink("orders", at["Currency"], None, measures, ("rate_to_cad",), AS_OF, (("CAD", (("EUR", "1.5"),)),))
        place = PlaceLink("orders", "City", at["City"], "city", BRIDGE, True, 5, 4) if pair == "place" else None
        entities = (EntityLink("orders", "Customer", at["Customer"], "bank", "bank", banks, False, True, 4, True),) \
            if pair == "entity" else ()
        _use_fake_reader()
        with patch.object(here, "ORDERS", orders), scratch_database() as database:
            _knowledgebase(database)
            if pair == "entity":
                assert database.replace_mapping("orders", "Customer", "bank", "qid", MAPPING_KNOWLEDGEBASE, [
                    (name, "bank", qid, country, qid, qid, "") for name, qid, country in
                    (("Ann", "QB1", "France"), ("Bob", "QB2", "France"), ("Cy", "QB3", "Japan"), ("Di", "QB4", "Japan"))]) == banks
                database.connection.execute('CREATE TABLE knowledgebase."bank" ("qid" TEXT, "country" TEXT)')
                database.connection.executemany('INSERT INTO knowledgebase."bank" VALUES (?, ?)',
                                                [("QB1", "Q142"), ("QB2", "Q142"), ("QB3", "Q17"), ("QB4", "Q17")])
                database.connection.commit()
            tables = normalize_tables([orders, CUSTOMERS])
            key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
            links = RequestLinks({"orders": tuple(order), "customers": tuple(CUSTOMERS["columns"])},
                                 (place,) if place else (), entities, (), (money,))
            return connected_workbook(key, plain, links, database.connection, "CAD")[1].catalog

    expected = {   # pair -> (the columns that leave lines out, each with its own (rows, of); the lines left out once)
        "place": ({("City", "city"): (1, 5), ("Amount", CONVERTED): (2, 5)}, 3, ["JPY", "Atlantis"]),
        "entity": ({("Customer", "bank"): (1, 5), ("Amount", CONVERTED): (2, 5)}, 3, ["JPY", "Ed"]),
        "two conversions": ({("Amount", CONVERTED): (2, 5), ("Fee", CONVERTED): (2, 5)}, 2, ["JPY"]),
    }
    for pair, (columns, rows, names) in expected.items():
        for order in (written, written[::-1]):
            catalog = connect(order, pair)
            got = _names(catalog)
            amount = Col("t0", got.index(f"Amount{ARROW}CAD"))
            linked = {"two conversions": f"Fee{ARROW}CAD", "place": f"City{ARROW}country",
                      "entity": f"Customer (bank){ARROW}country"}[pair]
            assert linked in got, (pair, got)
            other = Col("t0", got.index(linked))
            if pair == "two conversions":
                # the total reads both over every line (the amounts less the fees); the breakdown keeps the lines
                # whose fee is above 0 in CAD, so the fee's conversion drops the JPY lines before the amount reads them
                # and the fee's column alone accounts for them
                programs = {"total": Calc(Agg(SUM, amount, "t0"), MINUS, Agg(SUM, other, "t0")),
                            "breakdown": Breakdown(SUM, amount, "t0", (Col("t0", got.index("Customer")),),
                                                   where=(Compare(other, GT, 0.0),))}
            else:
                # the total reads the country as a condition (the lines it keeps: every line but the one it cannot
                # place), the breakdown groups by it
                programs = {"total": Agg(SUM, amount, "t0", (NotEquals(other, "Germany"),)),
                            "breakdown": Breakdown(SUM, amount, "t0", (other,))}
            for shape, program in programs.items():
                label = (pair, order[0], shape)
                missed = unmatched(catalog, program)
                assert missed is not None, label
                record = converted(spec, prepare(program, RequestTables(catalog)), catalog, missed)
                assert record["status"] == "partial", (label, record["status"], missed)
                assert record["reason"].endswith("had no rate and are left out"), record["reason"]
                each = {(column["column"], column["entity"]): (column["rows"], column["of"]) for column in missed["columns"]}
                want = dict(columns)
                if pair != "two conversions" and shape == "total":
                    want[("Amount", CONVERTED)] = (2, 4)     # the line the condition cannot place is never read
                if pair == "two conversions" and shape == "breakdown":
                    del want[("Amount", CONVERTED)]
                assert each == want, (label, each, want)
                assert (missed["rows"], missed["names"]) == (rows, names), (label, missed)
                assert (missed["column"], missed["entity"]) == (missed["columns"][0]["column"], missed["columns"][0]["entity"])
    # contrast: the place alone leaves a line out and every amount it reads has its rate: the conversion is whole
    catalog = connect(written, "place")
    got = _names(catalog)
    france = Agg(SUM, Col("t0", got.index(f"Amount{ARROW}CAD")), "t0", (NotEquals(Col("t0", got.index(f"City{ARROW}country")), "Japan"),))
    missed = unmatched(catalog, france)
    assert [(c["column"], c["entity"]) for c in missed["columns"]] == [("City", "city")], missed
    assert converted(spec, prepare(france, RequestTables(catalog)), catalog, missed)["status"] == "satisfied"
    print("  PASS  every column an answer leaves lines out of is counted, whatever its kind and order")


def _served_as_sent(sheets, programs, kind="answered", links=None):
    """A question over ``sheets`` ((the name on the tab, its rows), ...) as the engine serves it: the request validated,
    each sheet parsed, the answer decorated with its columns' lineage. ``programs`` gives the listed programs of the
    workbook's catalog, the first the pick, in the choice's place."""
    from engine.deterministic.context import analysis_execution_context
    from engine.program import answer as path
    from engine.program.closed import answer_key
    from engine.program.execute import run
    from engine.program.output import read_as
    from engine.provenance import ProvenanceContext
    from engine.request_validation import validate_tables
    from engine.server import _parsed_tables

    sent = validate_tables([{"name": name, "data": "\n".join(",".join(str(cell) for cell in row) for row in rows)} for name, rows in sheets])
    tables, held, seen = _parsed_tables(sent), path.answer, {}

    def stood_in(question, prepared, store, active_sheet=None):
        listed = tuple(programs(prepared.catalog))
        seen["lines"] = lines = tuple(read_as(program, prepared.catalog) for program in listed)
        rows = tuple(tuple(run(program, store).rows) for program in listed)
        weights = {**{f"r{at:02d}": 0.8 if at == 0 else 0.1 for at in range(len(listed))}, "none": 0.1}
        return path.Answer(kind, listed[0], rows[0], lines[0], 0.8, (), lines, rows, tuple(answer_key(each) for each in rows), weights, 0,
                           listed, 0, 1 if len(listed) > 1 else None, False, False, 0.8)

    _use_fake_reader()
    path.answer = stood_in
    try:
        with scratch_database() as database, analysis_execution_context({"slug": "asked", "revision": 1}, "conv"):
            if links is not None:
                database.link_with(lambda _tables: links)
            context = ProvenanceContext(tables, uploaded_count=len(tables))
            planner = TableQuery.__new__(TableQuery)
            return context.decorate_response(_with_transport(FakeTransport(lambda *a: {}), lambda: planner.serve(tables, "the total amount"))), seen.get("lines")
    finally:
        path.answer = held


def _column_of(catalog, tab, name):
    from engine.program.language import Col

    table = next(table for table in catalog.tables if table.table.tab == tab and any(column.name == name for column in table.columns))
    return Col(table.id, [column.name for column in table.columns].index(name))


def _said(value, names, skip=("name", "table")):
    """Every text of a response that holds one of ``names`` as a word, but for the engine's own keys (a table's and a
    column's identifiers, the computation's evidence)."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key not in (*skip, "computation", "sql", "ast"):
                yield from _said(item, names)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _said(item, names)
    elif isinstance(value, str) and any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", value) for name in names):
        yield value


def test_an_answer_calls_each_sheet_by_the_name_on_its_tab() -> None:
    """The owner's sidebar (2026-12-25): "Sheet1" read "sheet1", and "Sales (US)" would read "sales_us". The engine keeps
    its identifiers for SQL, links and the models' records; the read-as line, the reason, the steps and the columns'
    lineage call a sheet what its tab is called."""
    from engine.program.language import Agg, Breakdown, Equals
    from engine.program.names import SUM

    sales = [["Customer", "Region", "Amount"], ["Ann", "East", 120], ["Bob", "West", 80], ["Cy", "East", 45.5]]
    tiers = [["Customer", "Tier"], ["Ann", "Gold"], ["Bob", "Silver"], ["Cy", "Gold"]]

    def programs(catalog):
        amount, region = _column_of(catalog, "sales_us", "Amount"), _column_of(catalog, "sales_us", "Region")
        return [Agg(SUM, amount, amount.table, (Equals(region, "east"),)), Breakdown(SUM, amount, amount.table, (region,))]

    response, stated = _served_as_sent([("Sales (US)", sales), ("Q3 Customers", tiers)], programs, kind="warned")
    assert response["valid"] and response["result"]["rows"] == [[165.5]], response["error"]
    assert response["read_as"] == 'the total of Amount on "Sales (US)" where Region is "East"', response["read_as"]
    assert response["views"][0]["inputs"] == ["Sales (US)"], response["views"][0]
    assert response["result"]["column_provenance"][0]["inputs"] == ["Sales (US).Amount"]
    assert not list(_said(response, ("sales_us", "q3_customers"))), list(_said(response, ("sales_us", "q3_customers")))
    assert [table["name"] for table in response["tables"]] == ["sales_us", "q3_customers"], "the engine's own keys stay"
    # What the choice is asked is worded as it was: on the identifiers.
    assert stated == ('the total of Amount on "sales_us" where Region is "East"', 'the total of Amount for each Region on "sales_us"'), stated

    # The same cells under another name of the same identifier: nothing kept of the first request names the second's.
    response, _ = _served_as_sent([("Sales - US", sales), ("Q3 customers", tiers)], programs, kind="warned")
    assert response["read_as"] == 'the total of Amount on "Sales - US" where Region is "East"', response["read_as"]
    assert not list(_said(response, ("Sales (US)", "Q3 Customers"))), response

    # A cell that spells the identifier is the sheet's own, and stays as it is written.
    odd = [["Region", "Amount"], ["sales_us", 7], ["East", 3]]
    response, _ = _served_as_sent([("Sales (US)", odd)], lambda c: [Breakdown(SUM, _column_of(c, "sales_us", "Amount"), "t0",
                                                                             (_column_of(c, "sales_us", "Region"),))])
    assert response["read_as"] == 'the total of Amount for each Region on "Sales (US)"', response["read_as"]
    assert sorted(response["result"]["rows"]) == [["East", 3], ["sales_us", 7]], response["result"]["rows"]

    # Two names of one identifier, neither Latin: each keeps its own.
    pair = [("2024 売上", [["品目", "Amount"], ["a", 1], ["b", 2]]), ("2024 顧客", [["氏名", "Total"], ["c", 5], ["d", 6]])]
    for tab, header, total in ((0, "Amount", 3), (1, "Total", 11)):
        def alone(catalog, tab=tab, header=header):
            return [Agg(SUM, _column_of(catalog, list(dict.fromkeys(t.table.tab for t in catalog.tables))[tab], header), catalog.tables[tab].id, ())]
        response, _ = _served_as_sent(pair, alone)
        assert response["read_as"] == f'the total of {header} on "{pair[tab][0]}"' and response["result"]["rows"] == [[total]], response["read_as"]


def test_months_tabs_read_as_one_answer_with_the_names_on_the_tabs() -> None:
    """Three months' tabs read as one table: the answer's rows named each month's tab by its identifier ("jan_2026") under
    a heading that was a store key ("key_0"), and its read-as line had an empty name there."""
    from engine.program.language import Agg, Breakdown, Col, Equals
    from engine.program.names import SUM

    months = [(f"{month} 2026", [["Product", "Region", "Amount"], ["Pens", "East", first], ["Ink", "West", second], ["Paper", "North", third]])
              for month, first, second, third in (("Jan", 10, 20, 5), ("Feb", 30, 25, 15), ("Mar", 7, 8, 9))]

    def programs(catalog):
        family = next(table for table in catalog.tables if table.kind == "family")
        amount = Col(family.id, [column.name for column in family.columns].index("Amount"))
        return [Breakdown(SUM, amount, family.id, (Col(family.id, family.tab_position),))]

    response, _ = _served_as_sent(months, programs)
    assert response["read_as"] == 'the total of Amount for each Sheet on "Jan 2026" and "Feb 2026" and "Mar 2026" together', response["read_as"]
    assert response["result"]["columns"][0] == "Sheet" and response["result"]["rows"] == [["Jan 2026", 35], ["Feb 2026", 70], ["Mar 2026", 24]], response["result"]
    assert not list(_said(response, ("jan_2026", "feb_2026", "mar_2026"))), list(_said(response, ("jan_2026", "feb_2026", "mar_2026")))

    def one_month(catalog):
        family = next(table for table in catalog.tables if table.kind == "family")
        amount = Col(family.id, [column.name for column in family.columns].index("Amount"))
        return [Agg(SUM, amount, family.id, (Equals(Col(family.id, family.tab_position), "feb_2026"),))]

    response, _ = _served_as_sent(months, one_month)
    assert response["result"]["rows"] == [[70]] and 'is "Feb 2026"' in response["read_as"], response["read_as"]


def test_the_retry_is_asked_about_the_sheets_by_the_names_on_their_tabs() -> None:
    """The retry's reason and its query are shown to the person: it is asked over their sheets' own names, the tab in
    view among them."""
    from unittest.mock import patch

    from engine import retry as module
    from engine.request_validation import validate_tables
    from engine.server import _parsed_tables

    asked = {}

    def stood_in(question, tables, guard, in_view=None):
        asked.update(tables=[table["name"] for table in tables], in_view=in_view)
        return module.Retried(True, None, "", (), (), "no such column")

    tables = _parsed_tables(validate_tables([{"name": "Sales (US)", "data": "Region,Amount\nEast,1\nWest,2"},
                                             {"name": "Q3 Customers", "data": "Customer,Tier\nAnn,Gold\nBob,Silver"}]))
    _use_fake_reader()
    with scratch_database() as database, patch.object(module, "retry", stood_in):
        database.active_sheet = "q3_customers"
        planner = TableQuery.__new__(TableQuery)
        _with_transport(FakeTransport(lambda *a: {}), lambda: planner.retry_answer(tables, "which tier has Ann?"))
    assert asked == {"tables": ["Sales (US)", "Q3 Customers"], "in_view": "Q3 Customers"}, asked


TESTS = [
    test_the_sheets_are_told_as_the_engine_reads_them,
    test_an_answer_calls_each_sheet_by_the_name_on_its_tab,
    test_months_tabs_read_as_one_answer_with_the_names_on_the_tabs,
    test_the_retry_is_asked_about_the_sheets_by_the_names_on_their_tabs,
    test_a_decided_readings_trail_is_the_sheets_a_person_builds,
    test_a_trail_shows_what_a_key_holds_as_both_tables_combined,
    test_a_filter_on_a_converted_amount_reads_the_calculated_sheet,
    test_a_ranked_answers_sheets_name_what_they_show_and_its_output_is_the_result,
         test_a_filter_sheet_is_shown_only_where_it_drops_lines_and_says_empty_in_words,
         test_a_grouping_sheet_is_named_and_headed_by_what_it_shows,
         test_a_total_by_month_heads_its_month_by_what_it_computes,
         test_a_number_condition_reads_is_a_number_not_is_not_empty,
         test_a_second_sheet_of_one_step_is_numbered_never_named_by_its_table_id,
         test_an_amount_a_key_reaches_is_converted_on_the_sheets_and_its_table_shown_whole,
         test_a_keyed_tables_own_column_that_restates_a_converted_amount_leaves_the_amounts_product_on_the_sheet,
         test_a_column_a_keyed_table_holds_twice_or_another_keyed_table_restates_stands_only_on_its_own_tables_side,
         test_a_keyed_tables_own_column_that_keys_a_third_table_stands_on_its_own_tables_side, test_a_table_two_keys_reach_is_on_the_combined_sheet_by_the_key_the_reading_reads, test_two_sides_of_one_table_on_one_sheet_are_headed_by_their_keys,
         test_a_difference_and_a_total_across_columns_are_headed_as_a_spreadsheet_writes_them,
         test_a_shares_two_totals_are_headed_apart_and_its_ratio_names_them,
         test_an_anchored_reading_and_an_absence_keep_the_uploads_columns_in_the_requests_words,
    test_every_program_form_reads_in_the_requests_words,
         test_a_served_total_is_recomputed_by_what_its_column_computes,
         test_a_count_of_groups_and_a_day_of_the_week_read_alike_on_every_sheet_once_served,
         test_a_percentile_and_a_correlation_are_headed_by_the_answers_words_once_served,
         test_a_line_picked_by_its_label_is_a_filtered_sheet_the_total_reads,
         test_the_returned_workbook_still_matches_the_execution,
         test_a_retried_answer_shows_the_rows_its_own_query_returns,
    test_a_replys_query_defines_every_step_it_reads,
    test_each_condition_a_reading_states_is_a_filtered_sheet_or_kept_whole,
         test_the_sheet_contract_rejects_a_trail_broken_each_way,
    test_a_row_label_or_position_is_a_real_filter_even_on_an_all_record_sheet,
    test_served_rank_and_output_boundaries,
    test_every_column_an_answer_leaves_lines_out_of_is_counted_whatever_its_order,
    test_an_answer_says_which_lines_its_link_matched_nothing_on,
    test_a_decided_readings_trail_names_and_badges_what_it_reads,
    test_the_retry_reads_what_the_links_reach,
    test_a_key_matched_by_its_format_joins_through_its_mapping,
    test_a_key_and_what_it_reaches_hold_the_other_tables_values,
    test_an_answer_names_a_column_a_key_reaches_by_its_sheets_header,
    test_a_place_column_reaches_its_country_continent_currency_and_population,
    test_a_state_reaches_its_population_and_an_element_its_symbol_atomic_number_and_mass,
    test_a_currency_the_knowledgebase_holds_of_a_place_is_not_its_lines_currency,
    test_a_key_reaches_the_other_tables_columns,
    test_a_money_column_reads_in_the_target_currency_on_the_as_of_day,
    test_a_date_columns_rates_are_loaded_for_the_days_its_cells_are_read_as,
    test_a_sheet_that_states_its_rates_is_read_at_its_own_rates,
    test_a_currency_the_conversation_states_reads_in_the_target_currency,
    test_no_figure_takes_a_money_column_and_its_conversion,
    test_the_calculation_registry_reads_a_program_by_the_requests_names,
    test_the_request_tables_hold_the_reached_columns,
    test_a_linked_value_is_read_as_one_across_the_key_and_its_column,
    test_a_place_column_few_cells_match_is_not_linked,
    test_a_place_column_of_one_value_is_linked,
    test_a_key_whose_values_repeat_adds_nothing,
    test_a_reached_column_that_restates_the_lines_own_column_is_not_added,
    test_a_reached_number_the_sheet_measures_itself_is_not_added,
    test_a_reached_number_a_key_brings_that_the_sheet_measures_itself_is_not_added,
    test_a_link_on_another_column_at_that_place_is_not_placed,
    test_a_table_with_a_place_column_takes_no_entity_link,
    test_without_links_the_workbook_is_its_own,
    test_the_preparation_is_kept_by_what_the_links_reach,
    test_a_workbook_near_the_cache_is_kept_with_its_connected_form,
    test_connecting_reads_only_the_columns_a_link_adds,
    test_select_query_reads_the_connected_workbook_and_asks_the_currency_first,
    test_the_spider_evaluator_connects_the_keys_serving_finds,
    test_the_few_highest_numbers_a_figure_takes_are_one_filter_in_the_sheets_words,
    test_the_few_lines_another_columns_values_take_are_one_filter_in_the_sheets_words,
]


def main() -> int:
    print("=== the connected catalog: a request's links on its workbook ===")
    failed = 0
    for test in TESTS:
        try:
            test()
        except Exception as error:      # noqa: BLE001 - report every test
            failed += 1
            print(f"  FAIL  {test.__name__}: {type(error).__name__}: {error}")
    print(f"test_connected: {len(TESTS) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
