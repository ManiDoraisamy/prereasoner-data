"""The connected catalog (engine/program/connected.py) and the request's links that feed it (engine/prepared.py
RequestLinks, connected_workbook; engine/tables.py select_query). Hermetic: the request's database is a scratch one whose
mapping and knowledgebase tables the test writes itself, as production's world layer (engine/knowledge_bridges.py
request_links) holds them; engine.llm.DECISIONS_TRANSPORT is a fake and the stock reader's backbone a hashed fake
(tests/test_answer.py), so nothing reaches a network, a model file or Postgres.

usage: python -X utf8 -m tests.test_connected"""
from __future__ import annotations

import dataclasses
import sys

from engine.prepared import (MAPPING_KNOWLEDGEBASE, EntityLink, KeyLink, MoneyLink, PlaceLink, RequestLinks, connected_workbook, current_database,
                             mapping_name, prepared_workbook, scratch_database)
from engine.program.catalog import CatalogTable
from engine.program.closed import NONE, value_set_scores
from engine.program.connected import ARROW, LINK_MIN_CELLS, Link, Upload, conversion_targets, linked_columns, links_on
from engine.program.store import RequestTables, sql_table, text_column
from engine.tables import TableQuery, normalize_tables
from tests.test_answer import FakeTransport, _option, _use_fake_reader, _with_transport

ORDERS = {"name": "orders", "columns": ["Customer", "City", "Amount", "Currency"],
          "rows": [["Ann", "Paris", "100", "EUR"], ["Bob", "Lyon", "50", "EUR"], ["Cy", "Tokyo", "2000", "JPY"],
                   ["Di", "Osaka", "3000", "JPY"], ["Ed", "Atlantis", "10", "EUR"]]}
CUSTOMERS = {"name": "customers", "columns": ["Customer", "Tier"],
             "rows": [["Ann", "Gold"], ["Bob", "Silver"], ["Cy", "Gold"], ["Di", "Bronze"], ["Ed", "Gold"]]}
BRIDGE = mapping_name("orders", "City", "city", "qid")     # the City column's mapping into the knowledgebase
AS_OF = "2026-11-18"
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
    c.execute('CREATE TABLE knowledgebase."exchange_rate" ("currency_code" TEXT, "date" TEXT, "rate_to_usd" REAL, "rate_to_gbp" REAL)')
    c.executemany('INSERT INTO knowledgebase."exchange_rate" VALUES (?, ?, ?, ?)',
                  [("EUR", AS_OF, 1.1, 0.85), ("JPY", AS_OF, 0.0067, 0.0052), ("EUR", "2026-11-17", 1.0, 0.8)])
    c.commit()


def _tables(customers=CUSTOMERS):
    return normalize_tables([ORDERS, customers])


def _connected(target=None, customers=CUSTOMERS, links=None, tokyo=13_960_000):
    """(plain key, plain preparation, connected key, connected preparation) on a fresh scratch database."""
    _use_fake_reader()
    tables = _tables(customers)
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
    print("  PASS  a key matched by its format joins through its mapping")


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


TESTS = [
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
    test_a_key_whose_values_repeat_adds_nothing,
    test_a_reached_column_that_restates_the_lines_own_column_is_not_added,
    test_a_reached_number_the_sheet_measures_itself_is_not_added,
    test_a_reached_number_a_key_brings_that_the_sheet_measures_itself_is_not_added,
    test_a_link_on_another_column_at_that_place_is_not_placed,
    test_a_table_with_a_place_column_takes_no_entity_link,
    test_without_links_the_workbook_is_its_own,
    test_the_preparation_is_kept_by_what_the_links_reach,
    test_connecting_reads_only_the_columns_a_link_adds,
    test_select_query_reads_the_connected_workbook_and_asks_the_currency_first,
    test_the_spider_evaluator_connects_the_keys_serving_finds,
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
