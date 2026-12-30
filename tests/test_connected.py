"""The connected catalog (engine/program/connected.py) and the request's links that feed it (engine/prepared.py
RequestLinks, connected_workbook; engine/tables.py select_query). Hermetic: the request's database is a scratch one whose
mapping and knowledgebase tables the test writes itself, as production's world layer (engine/knowledge_bridges.py
request_links) holds them; engine.llm.DECISIONS_TRANSPORT is a fake and the stock reader's backbone a hashed fake
(tests/test_answer.py), so nothing reaches a network, a model file or Postgres.

usage: python -X utf8 -m tests.test_connected"""
from __future__ import annotations

import copy
import dataclasses
import json
import re
import sys
from pathlib import Path

from engine.prepared import (MAPPING_KNOWLEDGEBASE, EntityLink, KeyLink, MoneyLink, PlaceLink, RequestLinks, connected_workbook, current_database,
                             mapping_name, prepared_workbook, scratch_database)
from engine.program.catalog import CatalogTable
from engine.program.closed import NONE, NamedSets, value_set_scores
from engine.program.connected import ARROW, LINK_MIN_CELLS, Link, Upload, conversion_targets, linked_columns, links_on
from engine.program.store import RequestTables, sql_table, text_column
from engine.tables import TableQuery, normalize_tables
from tests.test_answer import FakeTransport, _option, _use_fake_reader, _with_transport
from tests.test_deterministic_emitters import assert_one_query
from tests.test_program import _same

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


def _connected(target=None, customers=CUSTOMERS, links=None, tokyo=13_960_000, orders=ORDERS, others=(), said=None, days=None):
    """(plain key, plain preparation, connected key, connected preparation) on a fresh scratch database."""
    _use_fake_reader()
    tables = _tables(customers, orders, others)
    with scratch_database() as database:
        _knowledgebase(database, tokyo)
        key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
        connected_key, connected = connected_workbook(key, plain, links or _links(), database.connection, target, said, days)
        return key, plain, connected_key, connected


def _currency_record(question, catalog, program, asked, said=None, missed=None, sure=True):
    """The record an answer carries of its currency, None where it carries none (engine/tables.py serve): ``asked``, the
    currency the question wants its answer in, ``said``, what the sheet says of its columns of numbers."""
    from engine.calculations import ComputationEvidence, assess_currency
    from engine.program.answer import Currencies
    from engine.program.connected import amounts_read
    wanted = Currencies(asked, sure, said or {}, {}) if asked else None
    rows = assess_currency(question, ComputationEvidence((), amounts=amounts_read(catalog, program, wanted, missed)))
    return rows[0] if rows else None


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
    # what it reaches stands in the other table's own unit: that table's figures in thousands, this one's in full
    from engine.program.answer import prepare_catalog
    held = prepare_catalog(_connected()[3].catalog, scales={"t1": 3}).catalog.table("t0")
    assert (held.scale_of(tier), held.scale_of(names.index("Amount")), held.powers) == (3, 0, frozenset({3})), held.units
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


def test_a_column_a_key_reaches_stands_in_its_own_tables_unit() -> None:
    """A tab of offices over a tab of countries whose columns differ, "GDP (billion USD)" beside "Population (millions)":
    the GDP of an office's country, brought to the offices' tab by the key, is in billions there too, also where the copy
    stands at its origin's own position (a column both tabs write is not brought twice), and so is a boss's pay in thousands
    beside the staff's own. Contrast: the offices' own column keeps the unit its own tab says."""
    from engine.program import names as N
    from engine.program.answer import prepare_catalog
    from engine.program.language import Agg, Col, RowArithmetic
    from engine.program.units import in_full

    held = {"Ann": ("Paris", 485.5, 5.5), "Bob": ("Lyon", 593.3, 10.5), "Cy": ("Oslo", 811.2, 36.8), "Di": ("Rome", 404.2, 5.9), "Ed": ("Bern", 300.2, 5.6)}
    countries = {"name": "customers", "columns": ["Customer", "Town", "GDP (billion USD)", "Population (millions)"], "rows": [[name, *facts] for name, facts in held.items()]}
    listed = {"name": "orders", "columns": ["Customer", "Town"], "rows": [[name, held[name][0]] for name in ("Ann", "Cy", "Ann", "Di", "Ed", "Bob")]}
    units = {"t1": {"gdp (billion usd)": 9, "population (millions)": 6}}
    for orders, own in ((listed, ()), (ORDERS, ("Amount",))):
        links = RequestLinks({"orders": tuple(orders["columns"]), "customers": tuple(countries["columns"])}, (), (), (KEY,), ())
        _key, _plain, _connected_key, connected = _connected(customers=countries, orders=orders, links=links)
        catalog, names = connected.catalog, _names(connected.catalog)
        gdp, people = names.index(f"Customer{ARROW}GDP (billion USD)"), names.index(f"Customer{ARROW}Population (millions)")
        if orders is listed:
            assert (gdp, people) == (2, 3), f"the copies stand where their origins do: {names}"
        prepare_catalog(catalog, units=units)
        assert (catalog.unit_of(Col("t0", gdp)), catalog.unit_of(Col("t0", people))) == (9, 6)
        assert (catalog.table("t0").scale_of(gdp), catalog.table("t0").scale_of(people)) == (9, 6)
        assert all(catalog.table("t0").scale_of(names.index(name)) == 0 for name in own)
        figure = in_full(Agg(N.SUM, RowArithmetic(Col("t0", gdp), N.OVER, Col("t0", people)), "t0"), catalog)
        assert figure.measure.powers == (3, 0), figure
    staff = {"name": "orders", "columns": ["Name", "Boss", "Pay ($000)", "Desks"],
             "rows": [["Ann", "Cy", 41, 3], ["Bob", "Cy", 38, 2], ["Cy", "Di", 62, 1], ["Di", None, 90, 4], ["Ed", "Di", 47, 2]]}
    links = RequestLinks({"orders": tuple(staff["columns"]), "customers": tuple(CUSTOMERS["columns"])}, (), (), (KeyLink("orders", "Boss", 1, "orders", "Name", 0),), ())
    _key, _plain, _connected_key, connected = _connected(orders=staff, links=links)
    catalog, names = connected.catalog, _names(connected.catalog)
    pay = names.index(f"Boss{ARROW}Pay ($000)")
    prepare_catalog(catalog, units={"t0": {"pay ($000)": 3, "desks": 0}})
    assert [catalog.table("t0").scale_of(position) for position in (2, 3, pay)] == [3, 0, 3]
    print("  PASS  a column a key reaches stands in its own table's unit")


def test_a_converted_amount_stands_in_the_unit_its_amount_is_written_in() -> None:
    """Orders with "Amount (thousands)" beside a number written in full, read in dollars: the column of the converted amounts
    stood in no unit, so "total amount in millions of dollars" was a thousandth of it, and an amount asked "above 2 million"
    was held against the figures as if they were full (read in the code, 2026-12-28). It stands in its amount's unit, the
    orders' own and the one a key reaches at the customers alike. Contrast: a column of the other unit beside it keeps its
    own, a unit the whole table is in covers the converted column as every other, and no unit is told where none is read."""
    from engine.program import names as N
    from engine.program.answer import prepare_catalog
    from engine.program.execute import run
    from engine.program.language import Agg, Col, Stated
    from engine.program.units import in_full
    credited = {"name": "customers", "columns": ["Customer", "Tier", "Credit", "Cur"],
                "rows": [["Ann", "Gold", "500", "EUR"], ["Bob", "Silver", "200", "EUR"], ["Cy", "Gold", "90000", "JPY"], ["Di", "Bronze", "10000", "JPY"], ["Ed", "Gold", "50", "EUR"]]}
    links = RequestLinks({"orders": tuple(ORDERS["columns"]), "customers": tuple(credited["columns"])}, (PLACE,), (), (KEY,),
                         (MONEY, MoneyLink("customers", 3, None, (2,), ("rate_to_gbp", "rate_to_usd"), AS_OF)))
    own, reached = f"Amount{ARROW}USD", f"Customer{ARROW}Credit{ARROW}USD"
    for units, scales, want in (({"t0": {"amount": 3}, "t1": {"credit": 6}}, {}, (3, 6)), ({"t0": {"amount": 3}}, {}, (3, 0)), ({"t1": {"credit": 6}}, {}, (0, 6)), ({}, {"t0": 3, "t1": 6}, (3, 6)), ({}, {}, (0, 0))):
        _key, _plain, _connected_key, connected = _connected("USD", customers=credited, links=links)
        catalog, names = connected.catalog, _names(connected.catalog)
        for table in catalog.tables:     # the workbook is kept between the readings of this test
            table.scale, table.units = 0, {}
        prepare_catalog(catalog, units=units, scales=scales)
        orders = catalog.table("t0")
        assert (orders.scale_of(names.index(own)), orders.scale_of(names.index(reached))) == want, (units, scales, orders.units)
        assert (orders.scale_of(names.index("Amount")), orders.scale_of(names.index(f"Customer{ARROW}Credit"))) == want
        assert scales or all(orders.scale_of(position) == 0 for position, held in enumerate(names) if "Amount" not in held and "Credit" not in held), "every other column in full"
        told = in_full(Stated(Agg(N.SUM, Col("t0", names.index(own)), "t0"), power=6), catalog)
        assert told.unit == want[0] and abs(float(run(told, RequestTables(catalog)).rows[0][0]) - 209.5 * 10 ** (want[0] - 6)) < 1e-12, told     # 110 + 55 + 13.4 + 20.1 + 11 dollars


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
    a title over the header names the table and is no column, the total under the rows is told as one, a second table of the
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
        {"sheet": "Sales (US)", "tables": [{"title": "Sales by region", "rows": 3, "totals": 1, "columns": ["Region", "Units", "Sales"], "lines": None}]},
        {"sheet": "Q3 Customers", "tables": [{"title": None, "rows": 2, "totals": 0, "columns": ["Customer", "City"], "lines": None}]}], held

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
        assert sheet == {"sheet": "To do", "tables": [{"title": None, "rows": rows, "totals": 0, "columns": None, "lines": lines}]}, sheet


def test_a_question_is_asked_alike_on_every_day() -> None:
    """"Total amount for all European countries in GBP" was the one total on 29 of 30 days and a figure for each country on
    29 December 2026, with nothing on the sheet changed: an amount with no day of its own is read at the rate of the day it
    is asked on, and its digits stood in what the closed questions were asked, so each day the choice was asked another
    text (the demo sheet customer-orders on production; its odds between the two readings swung from 0.97 against 0.02 to
    0.36 against 0.61 over thirty days). A question is told such an amount by what it is, as an example of its column, and
    to the cent in the lines and the answers; nothing else a day changes stands in a call, and the figures served are the
    day's own. Contrast: what no day changes stands by its digits, an amount in the target already, one read at its own past
    day's rate or at the sheet's, a count, a name, a share and an amount as it stands. Negative: a line whose day is still
    to come, or a column a key brings from another tab, is at the day's rate as well."""
    from engine.currency_intent import CURRENCY_OWN
    from engine.deterministic.context import analysis_execution_context
    from engine.program.closed import _at_days_rate, choice_record, preview, sheet_state
    from engine.program.language import Agg, Breakdown, Calc, Col, Equals, Rank, RowArithmetic, Show, Stated, is_an_amount
    from engine.program.names import AVG, COUNT, HIGHEST, MINUS, OVER, SUM
    from tests.test_sql_ast import _hermetic_planner

    other_day = "2026-11-17"
    put = f"Amount{ARROW}GBP"
    pounds = {**ORDERS, "rows": [*ORDERS["rows"], ["Ann", "Paris", "70", "GBP"]]}

    def asked(question, leads, day):
        """(the rows served, every call's body) of a question on a day, its choice answered with the reading that starts so."""
        reads = {"form": [("agg", 0.9)], "aggregate": [("sum", 0.9)], "answer_type": [("number", 0.9)], "measure": [(put, 0.9)], "key": [("column t0.0: Customer", 0.9)],
                 "breakdown_key": [("Customer", 0.9)]}

        def rule(name, question, _state):
            if name == "convert":
                return {_option(question, "GBP"): 0.97}
            if name == "m00":
                return {CURRENCY_OWN: 0.9}
            if name == "reading":
                first = next((option for option, text in question["criteria"].items() if text.startswith(leads)), None)
                return {first: 0.9} if first else {}
            return {_option(question, needle): weight for needle, weight in reads.get(name, ()) if _option(question, needle)} or ({NONE: 0.9} if NONE in question["criteria"] else {})
        _use_fake_reader()
        transport = FakeTransport(rule)
        money = MoneyLink("orders", 3, None, (2,), ("rate_to_gbp", "rate_to_usd"), day)
        with scratch_database() as database, analysis_execution_context({"slug": "answer", "revision": 1}, "c_" + "0" * 32, execution_mode="verify"):
            _knowledgebase(database)
            database.connection.executemany('INSERT INTO knowledgebase."exchange_rate" VALUES (?, ?, ?, ?, ?)',
                                            [("JPY", other_day, 0.0071, 0.0049, other_day), ("GBP", other_day, 1.25, 1.0, other_day), ("GBP", AS_OF, 1.3, 1.0, AS_OF)])
            database.connection.commit()
            database.link_with(lambda _tables: _links(money=(money,)))
            planner = _hermetic_planner()
            response = _with_transport(transport, lambda: planner.serve([dict(pounds), dict(CUSTOMERS)], question))
        assert response["error"] is None, response["error"]
        return response["result"]["rows"], [told for body in transport.bodies if question in (told := json.dumps(body, sort_keys=True))]     # the loading's calls, asked once a workbook, name no question

    for question, leads, rows in (("total amount in GBP", f"the total of {put}", {AS_OF: [[232.0]], other_day: [[222.5]]}),
                                  ("total amount in GBP by customer", f"the total of {put}", None),
                                  ("who has the highest total amount in GBP", "", None)):
        (one, first), (two, second) = asked(question, leads, AS_OF), asked(question, leads, other_day)
        assert rows is None or (one, two) == (rows[AS_OF], rows[other_day]), (question, one, two)
        assert rows is not None or one != two or "highest" in question, (question, one)
        apart = sorted(re.sub(r"\d+\.\d\d(?!\d)", "#", body) for body in first), sorted(re.sub(r"\d+\.\d\d(?!\d)", "#", body) for body in second)     # but for the cents
        assert first and apart[0] == apart[1], (question, [body[:300] for body in set(apart[0]) ^ set(apart[1])][:2])
        assert not any(re.search(r"(?<![\d.])(85\.0|42\.5|15\.6|10\.4|80\.0|14\.2|9\.8)(?!\d)", body) for body in (*first, *second)), question     # 85.00, and never 85.0
        assert any("85.00" in body for body in first) and any("80.00" in body for body in second) and all("EUR in GBP" in body for body in first if "examples" in body and put in body), question
        assert rows is None or any("-> answer: 232.00" in body for body in first) and any("-> answer: 222.50" in body for body in second), question

    # what each cell is told as: the amount and both currencies where the rate is the day's, else the figure
    _key, _plain, _connected_key, connected = _connected("GBP", orders=pounds)
    catalog = connected.catalog
    names = _names(catalog)
    table, at = catalog.table("t0"), names.index(put)
    assert table.told == {at: ["100 EUR in GBP", "50 EUR in GBP", "2000 JPY in GBP", "3000 JPY in GBP", "10 EUR in GBP", None]}, table.told     # GBP has no rate row in this knowledgebase
    [shown] = [column for column in sheet_state(catalog, "total amount in GBP")["workbook"][0]["columns"] if column["header"] == put]
    assert shown["examples"] == ["100 EUR in GBP", "50 EUR in GBP", "2000 JPY in GBP"], shown
    amount, converted, customer = Col("t0", names.index("Amount")), Col("t0", at), Col("t0", names.index("Customer"))
    total = lambda column, *where: Agg(SUM, column, "t0", where)     # noqa: E731
    told = lambda program, *rows: choice_record(catalog, "q", [("so read", rows)], programs=(program,))[1]["reading"]["criteria"]["r00"].split("answer: ")[1]     # noqa: E731
    paris = Equals(Col("t0", names.index("City")), "paris")
    share = Calc(total(converted, paris), OVER, total(converted))
    for program, row, said in ((total(converted), (162.123456,), "162.12"), (share, (0.523456,), "0.523456"), (Calc(total(converted), OVER, Agg(COUNT, None, "t0", ())), (32.4242,), "32.42"),
                               (Breakdown(AVG, converted, "t0", (customer,)), ("Ann", 85.0), "Ann, 85.00"),
                               (Breakdown(SUM, converted, "t0", (customer,), also=((COUNT, None),)), ("Ann", 85.0, 2), "Ann, 85.00, 2"),
                               (Rank("group", "t0", HIGHEST, (), converted, key=customer, function=SUM, figure=True), (85.0, "Ann"), "85.00, Ann"),
                               (Show("t0", (customer, amount, converted), ()), ("Ann", 100.0, 85.0), "Ann, 100.0, 85.00"),
                               (total(amount), (5160.0,), "5160.0"), (Agg(COUNT, None, "t0", (Equals(customer, "ann"),)), (2,), "2"), (Calc(total(amount), MINUS, total(amount, paris)), (5060.0,), "5060.0")):
        assert told(program, row) == said, (program, told(program, row))
    of = lambda column: column == converted     # noqa: E731
    each = RowArithmetic(converted, OVER, amount)
    assert is_an_amount(Stated(total(converted), places=0), of) and is_an_amount(Agg(AVG, each, "t0", ()), of) and is_an_amount(Calc(total(amount), MINUS, total(converted)), of)
    assert not any(is_an_amount(program, of) for program in (None, Agg(COUNT, None, "t0", ()), share, Stated(share, per=100), total(amount), Agg(AVG, RowArithmetic(amount, OVER, converted), "t0", ())))
    # a ranking of columns holds them by their positions alone: "which is the higher, ..." over a converted column ended in an error
    assert is_an_amount(Rank("peer", "t0", HIGHEST, peers=(amount.position, at)), of) and not is_an_amount(Rank("peer", "t0", HIGHEST, peers=(amount.position, amount.position - 1)), of)
    forms, _uploads, programs = _census()
    assert len(programs) > 100 and all(isinstance(_at_days_rate(program, forms, 3), frozenset) for _title, program in programs)     # of every form there is
    assert preview([("Ann", 85.0)]) == "Ann, 85.0" and preview([("Ann", None)], {1}) == "Ann, None" and preview([("Ann", 0.00423), ("Bob", 0)], {0, 1}) == "Ann, 0.0042 | Bob, 0.00"
    lines = choice_record(catalog, "q", [("so read", [(1,)])], programs=(total(converted),))[0]["lines"]["t0"]
    assert [line[at] for line in lines] == ["85.00", "42.50", "10.40", "15.60", "8.50", ""], lines
    [held] = [column for sheet in connected.holds if sheet["tab"] == "orders" for column in sheet["columns"] if column["header"] == put]
    assert held == {"header": put, "kind": "number", "amounts in": "GBP"}, held

    # a past day's rate is that day's for good, one still to come is today's; a sheet's own rates have no day
    dated = {"name": "orders", "columns": ["Customer", "Date", "Amount", "Currency"], "rows": [["Ann", "2026-11-17", "100", "EUR"], ["Bob", "2026-12-24", "50", "EUR"], ["Ed", "2026-11-18", "10", "EUR"]]}
    links = RequestLinks({"orders": tuple(dated["columns"]), "customers": tuple(CUSTOMERS["columns"])}, (), (), (), (MoneyLink("orders", 3, 1, (2,), ("rate_to_gbp",), AS_OF),))
    _key, _plain, _connected_key, late = _connected("GBP", orders=dated, links=links)
    assert list(late.catalog.table("t0").told.values()) == [["80", "50 EUR in GBP", "8.5"]], late.catalog.table("t0").told
    stated = MoneyLink("orders", 3, None, (2,), ("rate_to_usd",), AS_OF, (("USD", (("EUR", "1.08"), ("JPY", "0.0065"))),))
    _key, _plain, _connected_key, own = _connected("USD", links=_links(money=(stated,)))
    assert own.catalog.table("t0").told == {}, own.catalog.table("t0").told

    # a column a key brings is told as on its own tab
    visits = {"name": "visits", "columns": ["Visit", "Customer"], "rows": [["v1", "Ann"], ["v2", "Cy"], ["v3", "Ann"]]}
    keyed = RequestLinks({"orders": tuple(ORDERS["columns"]), "customers": tuple(CUSTOMERS["columns"]), "visits": tuple(visits["columns"])}, (), (),
                         (KeyLink("visits", "Customer", 1, "orders", "Customer", 0),), (MONEY,))
    _key, _plain, _connected_key, reached = _connected("GBP", links=keyed, others=(visits,))
    [held] = [table for table in reached.catalog.tables if table.table.tab == "visits"]
    assert list(held.told.values()) == [["100 EUR in GBP", "2000 JPY in GBP", "100 EUR in GBP"]], held.told
    print("  PASS  a question is asked alike on every day")


def test_a_date_columns_rates_are_loaded_for_the_days_its_cells_are_read_as() -> None:
    """A conversion joins each line's rate on the day the compiled workbook reads its date cell as, so the request's
    links take the date column from the compiled table (engine/knowledge_bridges.py dated_column), not from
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
                        (["2026-11-17 23:02:00", "2026-11-18T09:30:00Z", "2026-11-17", "2026-11-18", "2026-11-17"],
                         ["2026-11-17", "2026-11-18", "2026-11-17", "2026-11-18", "2026-11-17"])):
        tables = normalize_tables([orders(dates), CUSTOMERS])
        _key, prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
        assert dated_column(prepared.catalog, "orders", orders(dates)["columns"]) == 1, dates
        assert prepared.catalog.table("t0").days[1] == read, prepared.catalog.table("t0").days[1]
        schema, _colidx, _tables = TableQuery.schema(TableQuery.__new__(TableQuery), tables, [])
        if dates is us:     # the observed reason: the schema calls no column of these a date
            assert not any(column["is_date"] for column in schema if column["table"] == "orders"), schema
    tables = normalize_tables([orders(us), CUSTOMERS])
    assert dated_column(_with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(normalize_tables([ORDERS, CUSTOMERS])))[1].catalog,
                        "orders", ORDERS["columns"]) is None, "a table with no date column converts at the as-of day"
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
    names = _names(cad.catalog)
    total = Agg(SUM, Col("t0", names.index(f"Amount{ARROW}CAD")), "t0", ())
    missed = unmatched(cad.catalog, total)
    assert missed is not None and missed["entity"] == CONVERTED and (missed["rows"], missed["of"]) == (2, 5), missed
    assert missed["column"] == "Amount" and missed["names"] == ["JPY"], "a line no rate reached is named by its currency code"
    assert unmatched(cad.catalog, Agg(SUM, Col("t0", names.index("Amount")), "t0", ())) is None, "the amounts as written leave none out"
    question = "total amount in CAD"
    partly = _currency_record(question, cad.catalog, total, "CAD", {Col("t0", 2): "own"}, missed)
    assert partly["reason"].endswith("2 of 5 had no rate and are left out")
    whole = _currency_record(question, cad.catalog, total, "CAD", {Col("t0", 2): "own"})
    assert whole["reason"] == "each amount is read in CAD at its exchange rate"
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


PRICED = {"name": "orders", "columns": ["Order", "Price (EUR)", "Cost", "Hours", "Placed", "Due"],
          "rows": [["O-1", "100", "40", "3", "2026-11-17", "2026-12-24"], ["O-2", "50", "20", "2", "2026-11-18", "2026-12-24"], ["O-3", "10", "5", "8", "2026-11-17", "2026-12-24"]]}


def test_an_amount_is_read_in_the_target_by_what_the_sheet_says_of_it() -> None:
    """A column of numbers is read in the currency asked for from the one the sheet says it is in ("Price (EUR)", cells such as
    "$1,240.00", a title), from each line's own where a column of codes gives it, whatever that is headed, and not at all
    where the sheet names none or the numbers are no money: the 21 English words of a header that were a money column, and
    the header "currency" that was its codes', read none of it ("Price (EUR)" asked in dollars, and "Montant" beside
    "Devise" in euros, were refused or answered with the euro lines alone on the engine live on 2026-12-28). It is exchanged on
    the day the sheet says it is of, today where it is of none or of a day still to come. Contrast: a currency the
    conversation states goes before what is read of the sheet; the amounts of the target's own currency are no conversion."""
    from engine.currency_intent import CURRENCY_OTHER, CURRENCY_OWN, CURRENCY_UNSAID
    from engine.program.language import Col

    price, cost, hours = (Col("t0", position) for position in (1, 2, 3))
    said = {price: "EUR", cost: CURRENCY_UNSAID, hours: NONE}
    money = MoneyLink("orders", None, 4, (1, 2, 3), ("rate_to_gbp", "rate_to_usd"), AS_OF)
    links = RequestLinks({"orders": tuple(PRICED["columns"]), "customers": tuple(CUSTOMERS["columns"])}, (), (), (), (money,))

    def read(said, days, target="USD", links=links, orders=PRICED):
        catalog = _connected(target, links=links, orders=orders, said=said, days=days)[3].catalog
        return {name: _column(catalog, name)[1] for name in _names(catalog)[len(orders["columns"]):]}
    placed = {f"Price (EUR){ARROW}USD": [100.0, 55.0, 10.0]}     # 1.0 dollar a euro on the 17th, 1.1 on the 18th
    today = {f"Price (EUR){ARROW}USD": [110.0, 55.0, 11.0]}
    assert read(said, {"t0": 4}) == placed and read(said, {}) == placed, "each line at the rate of the day it was placed; the link's own day where none is said"
    assert read(said, {"t0": None}) == today, "a yearly salary or a list price is of no one day: today's rate"
    assert read(said, {"t0": 5}) == today, "a day still to come has no rate yet"
    assert read({**said, cost: "EUR"}, {"t0": 4}) == {**placed, f"Cost{ARROW}USD": [40.0, 22.0, 5.0]}
    for told in (CURRENCY_UNSAID, CURRENCY_OTHER, NONE, CURRENCY_OWN, "USD"):
        assert read({price: told}, {"t0": 4}) == {}, f"no column of codes stands beside it, and it is told {told}"
    stated = dataclasses.replace(links, money=(MoneyLink("orders", None, 4, (2,), ("rate_to_gbp", "rate_to_usd"), AS_OF, code="EUR"),))
    assert read({cost: CURRENCY_UNSAID}, {"t0": 4}, links=stated) == {f"Cost{ARROW}USD": [40.0, 22.0, 5.0]}, "what the person said of it holds"

    lines = {**ORDERS, "columns": ["Customer", "City", "Montant", "Devise"]}
    coded = RequestLinks({"orders": tuple(lines["columns"]), "customers": tuple(CUSTOMERS["columns"])}, (), (), (), (MONEY,))
    amount = Col("t0", 2)
    assert read({amount: CURRENCY_OWN}, {}, links=coded, orders=lines) == {f"Montant{ARROW}USD": [110.0, 55.0, 13.4, 20.1, 11.0]}
    assert read({amount: "EUR"}, {}, links=coded, orders=lines) == {f"Montant{ARROW}USD": [110.0, 55.0, 2200.0, 3300.0, 11.0]}, "in euros on every line, whatever codes stand beside it"
    assert read({amount: CURRENCY_UNSAID}, {}, links=coded, orders=lines) == {}
    print("  PASS  an amount is read in the target by what the sheet says of it")


def test_what_an_answers_amounts_are_in_is_read_from_its_program() -> None:
    """An answer in a currency is told by the amounts its program reads (engine/program/connected.py amounts_read): read in it
    at their rates, in it as they stand on the lines it keeps, in another, or in none the sheet names. Until 2026-12-28 the
    names of the query's columns told it, and an amount no English word of its header named was none. Contrasts: a count, a
    share and a limit are no amounts of the answer; the name with the largest of amounts all in one currency is the same in
    every other, that of amounts in several is not; and an amount one key away is what its own sheet says of it."""
    from engine.currency_intent import CURRENCY_OWN, CURRENCY_UNSAID
    from engine.program.index import index_of
    from engine.program.language import Agg, Calc, Col, Compare, Equals, NotEquals, OneOf, Rank, Stated
    from engine.program.names import AVG, COUNT, ENTITY_GROUP, ENTITY_LINE, GT, HIGHEST, MAX, OVER, SUM

    asked, amount, code = "total amount in US dollars", Col("t0", 2), Col("t0", 3)
    usd = _connected("USD", said={amount: CURRENCY_OWN}, days={})[3].catalog
    read = Col("t0", _names(usd).index(f"Amount{ARROW}USD"))

    def told(program, wanted="USD", said=None, catalog=usd, question=asked, **more):
        record = _currency_record(question, catalog, program, wanted, {amount: CURRENCY_OWN} if said is None else said, **more)
        return None if record is None else (record["status"], record["realization"], record["figure"] if "figure" in record else None)
    total = Agg(SUM, amount, "t0")
    assert told(Agg(SUM, read, "t0")) == ("satisfied", "converted", True)
    assert told(total) is None, "the choice was offered the amount in dollars beside this one and took it as it stands"
    assert told(total, "KWD")[:2] == ("unmet", None)
    euros = Agg(SUM, amount, "t0", (Equals(code, "EUR"),))
    assert told(euros, "EUR") == ("satisfied", "identity", True), "the lines it keeps are in euros"
    assert told(Agg(SUM, amount, "t0", (NotEquals(code, "JPY"),)), "EUR") == ("satisfied", "identity", True)
    assert told(Agg(SUM, amount, "t0", (OneOf(code, ("EUR", "JPY")),)), "EUR")[:2] == ("unmet", None)
    assert told(Agg(SUM, amount, "t0", (Equals(Col("t0", 0), "Ann"),)), "EUR") == ("satisfied", "identity", True), "Ann's line is in euros"
    record = _currency_record(asked, usd, total, "KWD", {amount: CURRENCY_OWN})
    assert record["source_currency"] == {"state": "observed", "values": ["EUR", "JPY"]}, record

    # no amount of the answer: a count, a share, a limit a count keeps by
    assert told(Agg(COUNT, None, "t0")) is None and told(Agg(COUNT, None, "t0"), said={amount: CURRENCY_UNSAID}) is None
    above = Agg(COUNT, None, "t0", (Compare(read, GT, 20.0),))
    assert told(above) == ("satisfied", "converted", False), "a count of the amounts above 20 dollars names no currency beside it"
    share = Calc(Agg(SUM, read, "t0", (Equals(code, "EUR"),)), OVER, Agg(SUM, read, "t0"))
    assert told(share) == ("satisfied", "converted", False)
    assert told(Stated(Agg(SUM, read, "t0"), power=3)) == ("satisfied", "converted", False), "209.5 thousandths of a million are no dollars in full"
    assert told(Agg(AVG, read, "t0")) == ("satisfied", "converted", True)

    # an answer that is a name
    def top(measure):
        return Rank(ENTITY_LINE, "t0", HIGHEST, (), measure, (Col("t0", 0),))
    assert told(top(read)) == ("satisfied", "converted", False)
    assert told(top(amount), "KWD")[:2] == ("unmet", None), "3,000 yen are no more than 100 euros"
    assert told(top(amount), "KWD", {amount: "EUR"}) is None, "all in euros: the same name in dinars"
    grouped = Rank(ENTITY_GROUP, "t0", measure=amount, key=Col("t0", 1), function=SUM)
    assert told(grouped, "KWD")[:2] == ("unmet", None) and told(grouped, "KWD", {amount: "EUR"}) is None

    # a sheet that names no currency has its number; a column that is no money at all none
    assert told(total, "EUR", {amount: CURRENCY_UNSAID}) == ("satisfied", "unit_annotation", False)
    assert told(total, "EUR", {amount: NONE}) is None and told(total, None) is None

    # an amount reached by a key is what its own sheet says of it
    credited = {"name": "customers", "columns": ["Customer", "Tier", "Credit"],
                "rows": [["Ann", "Gold", "500"], ["Bob", "Silver", "200"], ["Cy", "Gold", "900"], ["Di", "Bronze", "100"], ["Ed", "Gold", "50"]]}
    links = RequestLinks({"orders": tuple(ORDERS["columns"]), "customers": tuple(credited["columns"])}, (), (), (KEY,), ())
    keyed = _connected(customers=credited, links=links)[3].catalog
    credit = Col("t0", _names(keyed).index(f"Customer{ARROW}Credit"))
    of = lambda says: told(Agg(SUM, credit, "t0"), "GBP", {Col("t1", 2): says}, keyed)     # noqa: E731
    assert of("GBP") == ("satisfied", "identity", True) and of("USD")[:2] == ("unmet", None) and of(CURRENCY_UNSAID) == ("satisfied", "unit_annotation", False)

    # a line's one amount that stands in one of two columns is in what its sheet says of those
    account = {"name": "account", "columns": ["Day", "Details", "Money out", "Money in"], "rows": [["2 May", "Rent", "312.5", ""], ["5 May", "Pay", "", "902.75"], ["6 May", "Fuel", "41.25", ""], ["9 May", "Refund", "", "140.5"]]}
    split = FakeTransport(lambda name, question, state: {"one": 0.97} if "in just one of its columns" in question["instructions"] else {})
    _key, prepared = _with_transport(split, lambda: prepared_workbook(normalize_tables([account])))
    largest = Agg(MAX, Col("t0", _names(prepared.catalog).index("Money out or Money in")), "t0")
    either = lambda out, into: told(largest, "GBP", {Col("t0", 2): out, Col("t0", 3): into}, prepared.catalog)     # noqa: E731
    assert either("GBP", "GBP") == ("satisfied", "identity", True) and either("USD", "USD")[:2] == either("GBP", "USD")[:2] == ("unmet", None) and either(NONE, NONE) is None
    # and so it is one key away, where no figure takes it beside a column it stands in, as on its own sheet
    files = ("files", ["File", "Entry"], [["a.pdf", "E3"], ["b.pdf", "E1"], ["c.pdf", "E2"], ["d.pdf", "E4"]])
    entries = ("account", ["Entry", *account["columns"][1:]], [[f"E{at}", *row[1:]] for at, row in enumerate(account["rows"], 1)])
    linked = _people_linked([files, entries], [("files", "Entry", "account", "Entry")], split.rule)[1].catalog
    out, into, one = (Col("t0", _names(linked).index(f"Entry{ARROW}{name}")) for name in ("Money out", "Money in", "Money out or Money in"))
    index = index_of(linked.table("t0"))
    assert index.one_money((out.position, one.position)) and index.one_money((one.position, into.position)) and not index.one_money((out.position, into.position))
    assert not any(one.position in held for held in index.peer_sets), index.peer_sets
    away = lambda said: told(Agg(MAX, one, "t0"), "GBP", {Col("t1", 2): said, Col("t1", 3): said}, linked)     # noqa: E731
    assert away("GBP") == ("satisfied", "identity", True) and away("USD")[:2] == ("unmet", None), (away("GBP"), away("USD"))

    # the lines a question keeps by a code are a filter, whether or not it wants a currency
    kept = Agg(COUNT, None, "t0", (Equals(code, "EUR"),))
    assert told(kept, None, question="how many orders in EUR") == ("satisfied", "currency_filter", None)
    assert told(Agg(COUNT, None, "t0", (NotEquals(code, "EUR"),)), None, question="orders not in EUR") == ("satisfied", "currency_exclusion", None)
    assert told(Agg(COUNT, None, "t0", (Equals(Col("t0", 1), "EUR"),)), None, question="how many orders in EUR") is None, "no column of codes holds it"
    print("  PASS  what an answer's amounts are in is read from its program")


def test_a_figure_worked_out_for_each_line_is_in_the_currency_of_what_it_comes_of() -> None:
    """An amount added up for each row of another tab is a column no sheet says a currency of (Column.rolled): it is in that of
    the amounts it is worked out of, so that "what do the orders come to in dinars" is not served in euros and yen.
    Contrasts: what is worked out of an amount read in the currency asked for is in it, and a number of rows is no amount."""
    from engine.currency_intent import CURRENCY_OWN
    from engine.program.closed import Rolled
    from engine.program.language import Agg, Col
    from engine.program.names import SUM
    from engine.program.rolled import rolled

    amount = Col("t0", 2)
    usd = _connected("USD", said={amount: CURRENCY_OWN}, days={})[3].catalog
    read = Col("t0", _names(usd).index(f"Amount{ARROW}USD"))

    def told(catalog, program, wanted, said=CURRENCY_OWN):
        record = _currency_record("what do they come to", catalog, program, wanted, {amount: said})
        return None if record is None else (record["status"], record["realization"], record["figure"])

    def added_up(measure):
        catalog = rolled(usd, (Rolled("t0", 0, "t1", measure),))
        return catalog, Agg(SUM, Col("t1", len(catalog.table("t1").columns) - 1), "t1")
    assert told(*added_up(read), "USD") == ("satisfied", "converted", True) and told(*added_up(amount), "KWD")[:2] == ("unmet", None)
    assert told(*added_up(amount), "EUR", "EUR") == ("satisfied", "identity", True)
    assert told(*added_up(amount), "USD")[:2] == ("unmet", None), "no figure worked out of the dollars was offered beside it"
    assert told(*added_up(None), "KWD") is None, "how many rows there are is no amount"
    print("  PASS  a figure worked out for each line is in the currency of what it comes of")


def test_how_likely_a_currency_is_wanted_weighs_between_the_amounts_in_it_and_the_lines_in_it() -> None:
    """"Total amount of GBP orders in Europe" names pounds for which orders count. The convert question held wanting its
    amounts in them at 0.18, from CONVERT_OFFER on they are offered put in pounds, and the choice, told nothing of the 0.18,
    gave the total of all the orders in Europe, each put in pounds, 0.57 beside 0.37 for those in pounds: 1,889.31 for 810,
    very likely correct (chat.prereasoner.com beside two saved reference sheets, 2026-12-29). Contrast: where wanting them
    in it is likely the same choice gives every order put in pounds; and where the choice leaves no doubt of the amounts put
    in it, an even convert question takes nothing from them. Negative: a reading listed one way alone keeps what the choice
    gave it, one of other lines or another figure is no other way of it, and nothing is weighed on a workbook that reads its
    amounts in no other currency."""
    from engine.currency_intent import CURRENCY_OWN
    from engine.program.closed import settled_by_currency
    from engine.program.language import Agg, Breakdown, Calc, Col, Equals, Rank, Show
    from engine.program.names import AVG, COUNT, HIGHEST, MINUS, SUM

    orders = {**ORDERS, "rows": [["Ann", "Paris", "100", "GBP"], ["Bob", "Lyon", "50", "EUR"], ["Cy", "Tokyo", "2000", "JPY"], ["Di", "Osaka", "3000", "GBP"], ["Ed", "Atlantis", "10", "EUR"]]}
    _key, plain, _connected_key, connected = _connected("GBP", orders=orders)
    catalog = connected.catalog; names = _names(catalog)
    amount, coded, place, customer = (Col("t0", names.index(name)) for name in ("Amount", "Currency", f"City{ARROW}country{ARROW}continent", "Customer"))
    put, europe, pounds = Col("t0", names.index(f"Amount{ARROW}GBP")), Equals(place, "europe"), Equals(coded, "gbp")
    total = lambda column, *where: Agg(SUM, column, "t0", where)     # noqa: E731
    every, those, both, other = total(put, europe), total(amount, europe, pounds), total(put, pounds, europe), total(put)
    at = lambda *shares: {f"r{i:02d}": share for i, share in enumerate(shares)}     # noqa: E731
    near = lambda held, *shares: all(abs(held[f"r{i:02d}"] - share) < 5e-4 for i, share in enumerate(shares))     # noqa: E731
    said = settled_by_currency({**at(0.574, 0.306, 0.064), NONE: 0.02}, [every, those, both], catalog, 0.182)
    assert near(said, 0.2421, 0.5804, 0.1214) and said[NONE] == 0.02 and abs(sum(said.values()) - 0.964) < 1e-9, said
    assert near(settled_by_currency(at(0.574, 0.306, 0.064), [every, those, both], catalog, 0.97), 0.9259, 0.0149, 0.0031)
    assert near(settled_by_currency(at(0.98, 0.01), [every, those], catalog, 0.47), 0.9786, 0.0113), "a choice that leaves no doubt stands beside an even convert question"
    # the amounts as they stand on all lines are another way of it too; other lines or another figure are not
    assert near(settled_by_currency(at(0.6, 0.3, 0.1), [every, total(amount, europe), other], catalog, 0.2), 0.3, 0.6, 0.1)
    for beside in (other, total(amount, Equals(place, "asia"), pounds), Agg(AVG, amount, "t0", (europe, pounds)), Agg(COUNT, None, "t0", (europe, pounds)), total(amount, europe, Equals(coded, "eur"))):
        assert near(settled_by_currency(at(0.7, 0.2), [every, beside], catalog, 0.1), 0.7, 0.2), beside
    # in any form: a ranking, groups, a difference, a yes or a no
    for asked in (lambda column, *where: Rank("group", "t0", HIGHEST, where, column, key=customer, function=SUM), lambda column, *where: Breakdown(SUM, column, "t0", (customer,), where),
                  lambda column, *where: Calc(total(column, *where), MINUS, Agg(AVG, column, "t0", where)), lambda column, *where: Show("t0", (column,), where)):
        assert near(settled_by_currency(at(0.6, 0.4), [asked(put), asked(amount, pounds)], catalog, 0.2), 0.6 * 0.2 / 0.44, 0.4 * 0.8 / 0.44), asked(put)
    assert settled_by_currency(None, [every], catalog, 0.2) is None and settled_by_currency(at(0.5, 0.5), [total(amount), total(amount, pounds)], plain.catalog, 0.2) == at(0.5, 0.5)

    # two saved references that join the orders, each with amounts of its own, as the account of the fault had
    tiers = {"name": "tiers", "columns": ["Customer", "Tier", "Minimum order"], "rows": [["Ann", "Gold", 40], ["Bob", "Silver", 25], ["Cy", "Gold", 40], ["Di", "Bronze", 10], ["Ed", "Gold", 40]]}
    planned = {"name": "planned", "columns": ["City", "Estimated amount"], "rows": [["Paris", 120], ["Lyon", 60], ["Tokyo", 2500], ["Osaka", 2800], ["Atlantis", 15]]}
    references = RequestLinks({one["name"]: tuple(one["columns"]) for one in (ORDERS, tiers, planned)}, (PLACE,), (),
                              (KeyLink("orders", "Customer", 0, "tiers", "Customer", 0), KeyLink("orders", "City", 1, "planned", "City", 0)), (MONEY,))

    def served(wanted, beside=(CUSTOMERS,), links=None):
        """(the rows, the read-as line and the level) the whole path serves where the convert question holds pounds at ``wanted``
        and the choice leans to all the orders in Europe, each put in them."""
        from engine.deterministic.context import analysis_execution_context
        from tests.test_sql_ast import _hermetic_planner
        reads = {"form": [("agg", 0.9)], "aggregate": [("sum", 0.9)], "answer_type": [("number", 0.9)], "measure": [(f"Amount{ARROW}GBP", 0.45), ("column t0.2: Amount", 0.5)],
                 "value": [("Currency = 'GBP'", 0.45), ("= 'Europe'", 0.5)], "value_set": [("= 'Europe' and Currency = 'GBP'", 0.5), ("= 'Europe'", 0.45)], "m00": [("own", 0.9)]}

        def rule(name, question, _state):
            if name == "convert":
                return {_option(question, "GBP"): wanted, NONE: 1.0 - wanted}
            if name == "m00":
                return {CURRENCY_OWN: 0.9}
            if name == "reading":
                way = lambda start, end: next(option for option, text in question["criteria"].items() if text.startswith(start) and text.split(" -> ")[0].endswith(end))     # noqa: E731
                return {way(f'the total of Amount{ARROW}GBP on "orders"', 'is "Europe"'): 0.574, way('the total of Amount on "orders"', 'is "Europe" and Currency is "GBP"'): 0.37}
            return {_option(question, needle): weight for needle, weight in reads.get(name, ()) if _option(question, needle)} or ({NONE: 0.9} if NONE in question["criteria"] else {})
        _use_fake_reader()
        with scratch_database() as database, analysis_execution_context({"slug": "answer", "revision": 1}, "c_" + "0" * 32, execution_mode="verify"):
            _knowledgebase(database)
            database.connection.execute('INSERT INTO knowledgebase."exchange_rate" VALUES (?, ?, ?, ?, ?)', ("GBP", AS_OF, 1.3, 1.0, AS_OF))
            database.connection.commit()
            database.link_with(lambda _tables: links or _links())
            planner = _hermetic_planner()
            response = _with_transport(FakeTransport(rule), lambda: planner.serve([dict(orders), *map(dict, beside)], "total amount of GBP orders in Europe"))
        assert response["error"] is None, response["error"]
        return response["result"]["rows"], response["read_as"], response["check"]["level"]
    europe, pound = 'where City → country → continent is "Europe"', 'and Currency is "GBP"'
    assert served(0.18) == ([[100]], f'the total of Amount on "orders" {europe} {pound}', "likely_correct"), served(0.18)
    assert served(0.95) == ([[142.5]], f'the total of Amount{ARROW}GBP on "orders" {europe}', "likely_correct"), served(0.95)
    for wanted, level in ((0.12, "likely_correct"), (0.18, "likely_correct"), (0.33, "likely_wrong")):     # nearly even by then: served as it was, and warned
        said = served(wanted, (tiers, planned), references)
        assert said == ([[100]], f'the total of Amount on "orders" {europe} {pound}', level), (wanted, said)
    print("  PASS  how likely a currency is wanted weighs between the amounts in it and the lines in it")


def test_a_sheet_laid_out_anew_is_in_the_currency_of_the_columns_it_was_laid_out_from() -> None:
    """A budget with a month a column, turned so that each month is a line, holds the rent of every month in a column the
    sheet has not: its amounts are in what the sheet says of the months' columns."""
    from engine.program.catalog import Catalog
    from engine.program.language import Agg, Col
    from engine.program.names import SUM
    from engine.sheet import compile_workbook, workbook_from_json
    from engine.sheet.arranged import BY_COLUMN
    from tests.test_program import _laid_out
    rows = [["Item", "January", "February", "March"], ["Rent", 900, 900, 950], ["Food", 300, 280, 310], ["Travel", 40, 120, 60]]
    laid, table, _tables = _laid_out(rows, BY_COLUMN)
    own = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})))
    own.hold(laid)
    months = {Col(own.tables[0].id, position): "USD" for position in (1, 2, 3)}
    total = Agg(SUM, Col(table.id, next(column.position for column in table.columns if column.name == "Rent")), table.id)
    assert _currency_record("total in USD", own, total, "USD", months)["realization"] == "identity"
    held = _currency_record("total in KWD", own, total, "KWD", months)
    assert held["status"] == "unmet" and held["source_currency"]["values"] == ["USD"], held
    print("  PASS  a sheet laid out anew is in the currency of the columns it was laid out from")


PRICES = "Prices in Swiss francs,,,\n\nItem,Price,Fee,Ordered\nLamp,40,$2.50,2026-11-17\nDesk,210,$9.00,2026-11-18\nShelf,95,$4.25,2026-11-18\n"


def test_a_sheet_is_asked_which_currency_each_column_of_numbers_is_in() -> None:
    """The currency call shows a table as the sheet has it, the lines over it, each header with its unit and some cells as
    written, and asks of each column of numbers which currency it is in and of the table which of its days are its amounts'
    (engine/program/closed.py currency_record). Contrasts: a column a sign is written in is not offered "nothing says in which
    currency" ("$1,240.00" was held to say none as often as US dollars, and its total asked in euros was served as it stood,
    2026-12-28); what the knowledgebase added is no word of the sheet's and is not shown; a table with no days is asked for
    none; a wide workbook is asked in several calls."""
    from engine.currency_intent import CURRENCY_OTHER, CURRENCY_OWN, CURRENCY_UNSAID
    from engine.program.answer import currencies_of
    from engine.program.closed import CURRENCY_ASKED_MOST, currencies_said, currency_days, currency_record
    from engine.program.index import index_of
    from engine.program.language import Col
    from engine.tables import csv_table

    _use_fake_reader()
    priced = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook([csv_table(PRICES, "prices")]))[1].catalog
    table = priced.tables[0]
    price, fee = (Col(table.id, position) for position in (1, 2))
    state, questions, of, options, days = currency_record(priced, [fee, price], ["CHF", "USD"])
    shown = state["tables"][0]
    assert "Swiss francs" in shown["title"] + " ".join(shown.get("lines over it", ())), shown
    assert [(column["header"], column["cells"][0]) for column in shown["columns"]] == [("Item", "Lamp"), ("Price", "40"), ("Fee", "$2.50"), ("Ordered", "2026-11-17")], shown
    assert of == {"m00": price, "m01": fee} and options == {"c00": "CHF", "c01": "USD"} and days == {"d00": (table.id, {"d00": 3})}, (of, options, days)
    assert list(questions) == ["m00", "m01", "d00"] and '"Price"' in questions["m00"]["instructions"] and '"Fee"' in questions["m01"]["instructions"]
    assert set(questions["m00"]["criteria"]) == {"c00", "c01", CURRENCY_OWN, CURRENCY_OTHER, CURRENCY_UNSAID, NONE}
    assert set(questions["m01"]["criteria"]) == {"c00", "c01", CURRENCY_OWN, CURRENCY_OTHER, NONE}, "a sign says a currency"
    assert questions["d00"]["criteria"]["d00"] == "Ordered" and NONE in questions["d00"]["criteria"]

    # the likeliest is what is read, the first among equals; a day of something else is none
    read = {"m00": {"c00": 0.6, "c01": 0.4}, "m01": {"c01": 0.5, CURRENCY_OTHER: 0.5}, "d00": {"d00": 0.4, NONE: 0.6}}
    assert currencies_said(read, of, options) == {price: "CHF", fee: "USD"} and currency_days(read, days) == {table.id: None}
    assert currency_days({"d00": {"d00": 0.7, NONE: 0.3}}, days) == {table.id: 3}

    # the country a city lies in, its currency and its population are the knowledgebase's
    connected = _connected()[3].catalog
    amount = Col("t0", 2)
    state, questions, _of, _options, days = currency_record(connected, [amount], ["EUR"])
    assert [column["header"] for column in state["tables"][0]["columns"]] == [*ORDERS["columns"], f"Customer{ARROW}Tier"] and set(questions) == {"m00"} and not days, state

    # sixty columns of numbers and a column of days: three calls, the table's days asked once a call and one word for it
    names = [f"Site {at}" for at in range(60)]
    wide = {"name": "wide", "columns": ["Day", *names], "rows": [[f"2026-11-{day:02d}", *range(day, day + 60)] for day in (3, 4, 5, 6)]}
    catalog = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(normalize_tables([wide])))[1].catalog
    held = catalog.tables[0]
    columns = [Col(held.id, position) for position in index_of(held).number_columns]
    transport = FakeTransport(lambda name, question, state: {"d00": 0.9} if name.startswith("d") else {"c01": 0.9} if '"Site 7"' in question["instructions"] else {CURRENCY_UNSAID: 0.9})
    said, dated = _with_transport(transport, lambda: currencies_of(catalog, columns, ("EUR", "USD")))
    assert len(columns) == 60 and [sum(name.startswith("m") for name in body["questions"]) for body in transport.bodies] != [] and len(transport.bodies) == 3
    assert max(sum(name.startswith("m") for name in body["questions"]) for body in transport.bodies) == CURRENCY_ASKED_MOST
    assert {held.columns[column.position].name: code for column, code in said.items() if code != CURRENCY_UNSAID} == {"Site 7": "USD"} and len(said) == 60
    assert dated == {held.id: 0}
    empty = FakeTransport(lambda *a: {})
    assert _with_transport(empty, lambda: currencies_of(catalog, [], ("EUR",))) == ({}, {}) and not empty.bodies
    print("  PASS  a sheet is asked which currency each column of numbers is in")


def _marks_read(codes):
    """A loading that reads each mark a workbook's amounts are written with (engine/program/closed.py money_records) as ``codes`` gives it, any other to stand for none."""
    def rule(_name, question, state):
        marks = [mark for table in state.get("tables", ()) if isinstance(table, dict) for mark in table.get("lines by mark", ())]
        mark = next((mark for mark in marks if f'written with "{mark}"' in question["instructions"]), None)
        return {} if mark is None else {codes.get(mark, NONE): 0.99}
    return rule


def _written(cells, header="Amount", tab="orders"):
    """ORDERS' lines with their amounts written so, in no column of codes, as a tab."""
    return {"name": tab, "columns": ["Customer", "City", header], "rows": [[*row[:2], cell] for row, cell in zip(ORDERS["rows"], cells)]}


SIGNED = ("€100.00", "€50.00", "¥2,000", "¥3,000", "€10.00")
CODE_OF = {"€": "EUR", "¥": "JPY", "£": "GBP", "$": "USD"}


def test_a_currency_only_the_number_format_shows_is_told_by_the_cells() -> None:
    """Salaries typed as 52000 and shown as "$52,000.00" by their format alone reached the engine as bare numbers, and nothing
    said what "the total salary in euros" is to be converted from (10 of 83 real workbooks show their currency so, 2026-12-29). The
    upload's record carries what the format shows (engine/request_validation.py _import_beside), so the sheet tells a
    currency, the currency call reads the cells as the sheet shows them, and that nothing says the currency is no answer there.
    Every other call of the loading is the one of the plain numbers. Contrast: a format that shows a unit of weight tells none."""
    from engine import server
    from engine.currency_intent import CURRENCY_UNSAID
    from engine.program.closed import currency_record
    from engine.program.index import index_of
    from engine.program.language import Col

    record = {"sourceSheet": "Staff", "columnBindings": [{"name": name, "column": letter} for name, letter in (("Employee", "A"), ("Salary", "B"), ("Weight", "C"))],
              "titles": [[2, [["A", "Staff"]]]]}
    data = "Employee,Salary,Weight\nAnn,52000,61.5\nBo,47000,80\nCy,39000.5,72"

    def loaded(*beside):
        _use_fake_reader()
        transport = FakeTransport(lambda *_: {})
        table = server.sheet_table({"name": "staff", "data": data, "import": {**record, **({"besideNumbers": list(beside)} if beside else {})}})
        catalog = _with_transport(transport, lambda: prepared_workbook(normalize_tables([table])))[1].catalog
        (sheet,), questions, _of, options, _days = (lambda state, *rest: (state["tables"], *rest))(*currency_record(catalog, [Col("t0", 1), Col("t0", 2)], ("EUR", "USD")))
        cells = {column["header"]: column["cells"] for column in sheet["columns"]}
        return index_of(catalog.table("t0")).tells_a_currency, cells, [CURRENCY_UNSAID in question["criteria"] for question in questions.values()], sorted(body["input"] for body in transport.bodies)
    told, cells, unsaid, bodies = loaded(["B", "$", "", [[0, 3]]], ["C", "", " kg", [[0, 3]]])
    assert (told, cells["Salary"], cells["Weight"], unsaid) == (True, ["$52000", "$47000", "$39000.5"], ["61.5 kg", "80 kg", "72 kg"], [False, True]), (told, cells, unsaid)
    bare = loaded()
    assert bare[:3] == (False, {"Employee": ["Ann", "Bo", "Cy"], "Salary": ["52000", "47000", "39000.5"], "Weight": ["61.5", "80", "72"]}, [True, True]), bare[:3]
    assert bodies == bare[3], "what else is asked at the loading is asked of the numbers"
    assert not loaded(["C", "", " kg", [[0, 3]]])[0]
    print("  PASS  a currency only the number format shows is told by the cells")


def test_what_the_marks_of_a_workbooks_amounts_stand_for_is_read_once_at_its_loading() -> None:
    """"$" is the dollar of one of many countries, so what each mark stands for is asked of the workbook as its person wrote it
    (engine/program/closed.py money_records), beside three lines that write it, over the ISO 4217 codes and none: where the
    cells of one column of numbers write two marks or more, once for each different one. Contrasts: a workbook that writes one
    mark, or none, is asked nothing and has no such column, whatever the marks of its columns; and a mark read to stand for
    none keeps its own words."""
    from engine.program.closed import MONEY_LINES, money_codes, money_records

    def loaded(*tabs, codes=CODE_OF):
        _use_fake_reader()
        transport = FakeTransport(_marks_read(codes))
        prepared = _with_transport(transport, lambda: prepared_workbook(normalize_tables(list(tabs))))[1]
        asked = [body for body in transport.bodies if "lines by mark" in body["input"]]
        return prepared.catalog, asked
    catalog, [body] = loaded(_written(SIGNED))
    assert _names(catalog) == ["Customer", "City", "Amount", "Currency"] and _column(catalog, "Currency")[0] == ["EUR", "EUR", "JPY", "JPY", "EUR"]
    assert [question["instructions"].split('"')[-2] for question in body["questions"].values()] == ["€", "¥"], body["questions"]
    assert all(NONE in question["criteria"] and {"EUR", "JPY", "CNY"} <= set(question["criteria"]) for question in body["questions"].values())
    shown = json.loads(body["input"][len("STATE:\n"):])["tables"][0]
    assert shown["headers"] == ["Customer", "City", "Amount"] and shown["lines by mark"]["€"] == [["Ann", "Paris", "€100.00"], ["Bob", "Lyon", "€50.00"], ["Ed", "Atlantis", "€10.00"]][:MONEY_LINES], shown
    assert _column(loaded(_written(SIGNED, tab="another"), codes={"€": "EUR"})[0], "Currency")[0] == ["EUR", "EUR", "¥", "¥", "EUR"], "a mark read to stand for none"
    for cells in (("€100.00", "€50.00", "2,000", "3,000", "€10.00"), ("100", "50", "2000", "3000", "10")):
        catalog, asked = loaded(_written(cells))
        assert not asked and _names(catalog) == ["Customer", "City", "Amount"], cells
    apart = {"name": "bills", "columns": ["Bill", "Fee ($)", "Tax (€)"], "rows": [["b1", "$5", "€1"], ["b2", "$7", "€2"], ["b3", "$9", "€3"]]}
    assert loaded(apart)[1] == [], "each column in one currency"

    # two tabs alike, one in each: asked once, of the table that merges them
    first, second = (_written(cells, tab=tab) for cells, tab in ((("€100.00", "€50.00", "€20", "€30", "€10.00"), "paris"), (("¥2,000", "¥700", "¥900", "¥3,000", "¥40"), "osaka")))
    catalog, [body] = loaded(first, second)
    assert len(body["questions"]) == 2 and _column(catalog, "Currency", "f0")[0] == ["EUR"] * 5 + ["JPY"] * 5
    assert [catalog.table(tab).columns[2].unit for tab in ("t0", "t1")] == ["EUR", "JPY"]

    # more marks than one call holds: a second one, and the likeliest of each is its currency
    signs = [chr(code) for code in range(0x20A0, 0x20B0)]
    many, _asked = loaded({"name": "many", "columns": ["Item", "Price"], "rows": [[f"i{at}", f"{sign}{at + 5}"] for at, sign in enumerate(signs)]}, codes={})
    records = money_records(many)
    assert [len(questions) for _state, questions, _keys in records] == [12, 4] and [mark for _state, _questions, keys in records for mark in keys.values()] == signs
    assert money_codes({"m00": {"EUR": 0.6, NONE: 0.4}, "m01": {"JPY": 0.3, NONE: 0.7}}, {"m00": "€", "m01": "¥", "m02": "£"}) == {"€": "EUR"}
    print("  PASS  what the marks of a workbook's amounts stand for is read once at its loading")


def test_amounts_written_in_several_currencies_are_read_each_at_its_own_rate() -> None:
    """Eight invoices in dollars and three in euros were read as dollars all, and their total in US dollars was a sum at one rate
    (made-up sheets, 2026-12-29). Where the cells say each amount's currency, each is read at the rate of its own (engine/program/
    connected.py links_on): of one tab, of two tabs alike read as one table, and of a price a key reaches. The answer's record
    says so, and what is left out: an amount no mark says the currency of is in none. Contrasts: a tab whose own amounts are in
    one currency is read from that one, and an amount of the currency asked for stays as it is."""
    from engine.currency_intent import CURRENCY_OWN, CURRENCY_UNSAID
    from engine.program.connected import CONVERTED, unmatched
    from engine.program.index import index_of
    from engine.program.language import Agg, Col
    from engine.program.names import SUM
    from engine.sheet.currencies import UNSAID

    def read(target, *tabs, keys=(), said=None):
        """The catalog of ``tabs`` connected with their amounts of money (each tab's third column) in ``target``."""
        _use_fake_reader()
        tables = normalize_tables(list(tabs))
        links = RequestLinks({tab["name"]: tuple(tab["columns"]) for tab in tabs}, (), (), tuple(keys),
                             tuple(MoneyLink(tab["name"], None, None, (2,), ("rate_to_gbp", "rate_to_usd"), AS_OF) for tab in tabs))
        with scratch_database() as database:
            _knowledgebase(database)
            key, plain = _with_transport(FakeTransport(_marks_read(CODE_OF)), lambda: prepared_workbook(tables))
            return connected_workbook(key, plain, links, database.connection, target, said)[1].catalog

    usd = f"Amount{ARROW}USD"
    catalog = read("USD", _written(SIGNED), said={Col("t0", 2): "EUR"})     # what the sheet's call says of the column says it of none of its lines
    assert _column(catalog, usd)[1] == [110.0, 55.0, 13.4, 20.1, 11.0] and _names(catalog) == ["Customer", "City", "Amount", "Currency", usd], _names(catalog)
    total = Agg(SUM, Col("t0", _names(catalog).index(usd)), "t0")
    record = _currency_record("total in US dollars", catalog, total, "USD", {Col("t0", 2): CURRENCY_OWN})
    assert record["realization"] == "converted" and record["status"] == "satisfied", record
    plain = _currency_record("total in KWD", catalog, Agg(SUM, Col("t0", 2), "t0"), "KWD", {Col("t0", 2): "USD"})
    assert plain["status"] == "unmet" and plain["source_currency"]["values"] == ["EUR", "JPY"], ("the bare numbers are in what their cells say", plain)

    # one amount says no currency beside two that do: left out, and told
    unsaid = read("USD", _written(("€100.00", "50.00", "¥2,000", "¥3,000", "€10.00")))
    assert _column(unsaid, "Currency")[0] == ["EUR", UNSAID, "JPY", "JPY", "EUR"] and _column(unsaid, usd)[1] == [110.0, None, 13.4, 20.1, 11.0]
    total = Agg(SUM, Col("t0", _names(unsaid).index(usd)), "t0")
    missed = unmatched(unsaid, total)
    assert [(held["entity"], held["rows"], held["of"]) for held in missed["columns"]] == [(CONVERTED, 1, 5)], missed
    bare = _currency_record("total in KWD", unsaid, Agg(SUM, Col("t0", 2), "t0"), "KWD", {Col("t0", 2): CURRENCY_OWN})
    assert bare["status"] == "unmet" and CURRENCY_UNSAID not in bare["source_currency"]["values"], bare

    # two tabs alike: as one table each line at its own rate, and each tab from its one currency
    first, second = (_written(cells, tab=tab) for cells, tab in ((("€100", "€50", "€20", "€30", "€10"), "paris"), (("¥2,000", "¥1,000", "¥900", "¥3,000", "¥100"), "osaka")))
    both = read("USD", first, second, said={Col("t0", 2): "EUR", Col("t1", 2): "JPY"})
    assert _column(both, usd, "f0")[1] == [110.0, 55.0, 22.0, 33.0, 11.0, 13.4, 6.7, 6.03, 20.1, 0.67] and _column(both, usd, "t0")[1] == [110.0, 55.0, 22.0, 33.0, 11.0]
    assert _column(both, usd, "t1")[1] == [13.4, 6.7, 6.03, 20.1, 0.67]

    # a price a key reaches brings its currency with it
    prices = {"name": "products", "columns": ["Product", "Kind", "Price"], "rows": [["Lamp", "a", "€100"], ["Desk", "b", "¥2,000"], ["Pen", "a", "€10"]]}
    sold = {"name": "sold", "columns": ["Sale", "Product", "Units"], "rows": [["s1", "Lamp", "3"], ["s2", "Desk", "2"], ["s3", "Lamp", "1"], ["s4", "Pen", "5"]]}
    reached = read("USD", sold, prices, keys=(KeyLink("sold", "Product", 1, "products", "Product", 0),))
    names = _names(reached)
    assert _column(reached, f"Product{ARROW}Currency")[0] == ["EUR", "JPY", "EUR", "EUR"] and _column(reached, f"Product{ARROW}Price{ARROW}USD")[1] == [110.0, 13.4, 110.0, 11.0], names
    assert index_of(reached.table("t0")).money_apart[names.index(f"Product{ARROW}Price")] == names.index(f"Product{ARROW}Currency"), "given for each currency as at its own tab"
    print("  PASS  amounts written in several currencies are read each at its own rate")


def test_no_total_is_offered_of_a_tabs_amounts_in_several_currencies() -> None:
    """What each budget's expenses come to beside the budget (closed.rolled_record), and what several tabs come to a month
    (closed.gathered_record), are one figure a line: amounts of several currencies are not offered to be added up so, while the rows
    are still counted. Contrast: the same tabs in one currency."""
    from engine.program.closed import gathered_record, rolled_record
    signs = lambda sheet, position, written: (*sheet[:2], [[*row[:position], f"{written[at % len(written)]}{row[position]}", *row[position + 1:]] for at, row in enumerate(sheet[2])])     # noqa: E731
    for written, offered in (("€", True), ("€¥", False)):
        read = lambda sheets, keys: _people_linked(sheets, keys, _marks_read(CODE_OF))     # noqa: E731
        catalog = read([signs(SPENT, 2, written), ALLOWED], [("Expenses", "Category", "Budget", "Category")])[1].catalog
        _state, questions, _keys = rolled_record("Which categories are over budget?", catalog)
        assert any("'Amount' of its rows" in words for words in questions["rolled_00"]["criteria"].values()) is offered, (written, questions["rolled_00"]["criteria"])
        catalog = read([TAKINGS, signs(COSTS, 2, written)], [])[0].catalog
        _state, questions, _keys = gathered_record("What was our profit each month?", catalog)
        assert any("'Cost' of its rows" in words for words in questions["gathered_01"]["criteria"].values()) is offered, (written, questions["gathered_01"]["criteria"])
        assert any("how many rows" in words for words in questions["gathered_01"]["criteria"].values())


def test_a_sheet_says_of_each_amount_the_currency_its_own_cell_writes() -> None:
    """A sheet that says each amount's currency shows the amount itself as the figure it is: "€100" is 100 beside EUR, and what
    the cell writes stands in the upload alone. The sheets' contract holds each line to its own cell there, of its tab, its line and
    its column (tests/test_datasets.py _in_their_currencies): of two tabs that each hold Ann's 100, one in euros and one in dollars, a
    sheet that says the euros are dollars is refused, though the other tab writes a 100 of them (an outside review, 2026-12-29). So
    is a line in the header's currency whose cell writes another, a currency said of an amount that states none, and one sign
    read as two currencies. Each right sheet holds, a price's that a key reaches among them."""
    from engine import server
    from engine.program import names as N
    from engine.program.language import Col, Rank
    from engine.sheet.currencies import UNSAID
    from tests.test_datasets import sheet_contract

    def tab(name, header, *rows):
        return {"name": name, "columns": header, "rows": [list(row) for row in rows]}

    def answered(*tabs, codes=CODE_OF, keys=()):
        """(the answer that shows the highest amount in each currency, the request's tables): over the first table that says one."""
        _use_fake_reader()
        tables = normalize_tables(list(tabs))
        links = RequestLinks({held["name"]: tuple(held["columns"]) for held in tabs}, (), (), tuple(keys), ())
        with scratch_database() as database:
            key, plain = _with_transport(FakeTransport(_marks_read(codes)), lambda: prepared_workbook(tables))
            catalog = connected_workbook(key, plain, links, database.connection, None, None)[1].catalog
        table, code = next((one.id, column) for one in catalog.tables for column in one.columns if column.name.endswith("Currency"))
        amount = next(column for column in catalog.table(table).columns if column.name.endswith(("Amount", "Fee ($)", "Price")))
        program = Rank(N.ENTITY_LINE, table, N.HIGHEST, (), Col(table, amount.position), (Col(table, 1),), each=Col(table, code.position), apart=True)
        return _response(catalog, program, _served_record(catalog, program)), tables

    def refused(answer, said=None):
        """What the contract says of the answer's currencies, those of the lines ``said`` ({a line's place: a currency}) written instead."""
        response, tables = copy.deepcopy(answer)
        sheet = next(view for view in response["views"] if view["op"] == "convert")
        at = next(at for at, badge in enumerate(sheet["column_provenance"]) if badge.get("operation", "").startswith("read from "))
        for line, code in (said or {}).items():
            assert sheet["rows"][line][at] != code, (line, code)
            sheet["rows"][line][at] = code
        broken = sheet_contract(response, tables)
        assert said or not broken, broken
        return [one for one in broken if "'Currency' reads " in one]

    two = answered(*(tab(name, ["Customer", "Amount"], ["Ann", f"{sign}100"], ["Bob", f"{sign}50"], ["Cy", f"{sign}20"]) for name, sign in (("paris", "€"), ("boston", "$"))))
    assert not refused(two)
    assert refused(two, {0: "USD"}) and refused(two, {3: "EUR"}), "Ann's 100 of the one tab is the other's"
    assert refused(two, {line: code for line, code in enumerate(["USD"] * 3 + ["EUR"] * 3)}) and refused(two, {0: ""}) and refused(two, {0: UNSAID})

    of_header = answered(tab("fees", ["No", "Client", "Fee ($)"], ["1", "Halden", "1200.00"], ["2", "Ibsen", "€900.00"], ["3", "Jarvis", "760.00"], ["4", "Koch", "€1,450.00"]))
    assert not refused(of_header) and refused(of_header, {1: "USD"}) and refused(of_header, {0: "EUR"}) and refused(of_header, {0: UNSAID})
    unsaid = answered(_written(("€100.00", "50.00", "¥2,000", "¥3,000", "€10.00")))
    assert not refused(unsaid) and refused(unsaid, {1: "EUR"}) and refused(unsaid, {0: UNSAID})
    alike = answered(_written(("$100", "£100", "$100", "£70", "$10")), codes={"$": "CAD", "£": "GBP"})
    assert not refused(alike) and refused(alike, {2: "USD"}) and refused(alike, {1: "CAD"}), "one sign is one currency on every line"
    reached = answered(tab("sold", ["Sale", "Product", "Units"], ["s1", "Lamp", "3"], ["s2", "Desk", "2"], ["s3", "Lamp", "1"], ["s4", "Pen", "5"]),
                       tab("products", ["Product", "Kind", "Price"], ["Lamp", "a", "€100"], ["Desk", "b", "¥100"], ["Pen", "a", "€10"]), keys=(KeyLink("sold", "Product", 1, "products", "Product", 0),))
    assert not refused(reached) and refused(reached, {2: "JPY"}) and refused(reached, {1: "EUR"})
    by_format = answered(server.sheet_table({"name": "orders", "data": "Customer,Amount\nAnn,100\n\nBob,100\nCy,20", "import": {
        "sourceSheet": "orders", "columnBindings": [{"name": "Customer", "column": "A"}, {"name": "Amount", "column": "B"}], "titles": [[2, [["A", "Orders"]]]],
        "besideNumbers": [["B", "€", "", [[0, 1], [3, 1]]], ["B", "$", "", [[2, 1]]]]}}))
    assert not refused(by_format) and refused(by_format, {0: "USD"}) and refused(by_format, {1: "EUR"}) and refused(by_format, {1: UNSAID}), "what its number format alone shows"
    print("  PASS  a sheet says of each amount the currency its own cell writes")


def test_a_currency_is_asked_after_where_the_question_or_the_sheet_shows_one() -> None:
    """The convert question costs a call before the reading, so it is asked where a currency may be meant: the question names
    one, the lines give theirs, or the sheet's amounts are written in some (engine/tables.py TableQuery.currencies). Contrast:
    neither shows any, and nothing is asked. A currency there is no rate for is offered where the question's words name it: the
    answer then says what its amounts are in, and nothing is converted into one it did not ask for."""
    from engine.currency_intent import CURRENCY_OWN, CURRENCY_UNSAID
    from engine.program.answer import convert_target
    from engine.program.closed import CONVERT_OFFER, CONVERT_SURE
    from engine.program.language import Col

    assert convert_target({"EUR": 0.6, "USD": 0.3}) == "EUR" and convert_target({"USD": 0.3, "EUR": 0.3}) == "EUR", "the first among equals"
    assert convert_target({"EUR": CONVERT_OFFER}) == "EUR" and convert_target({"EUR": 0.09, "USD": 0.01}) is None and convert_target({}) is None

    plain = {"name": "staff", "columns": ["Employee", "Salary"], "rows": [["Ann", "52000"], ["Bo", "47000"], ["Cy", "39000"]]}
    signed = {**plain, "rows": [[name, f"${salary}"] for name, salary in plain["rows"]]}
    coded = {"name": "staff", "columns": ["Employee", "Salary", "Devise"], "rows": [["Ann", "52000", "EUR"], ["Bo", "47000", "JPY"], ["Cy", "39000", "EUR"]]}

    def wanted(sheet, question, target="EUR", chance=0.9, told=CURRENCY_UNSAID):
        """(what the question wants, the calls that asked for it, the names of the columns it is then read in)"""
        _use_fake_reader()
        tables = normalize_tables([sheet])

        def rule(name, asked, _state):
            if name == "convert":
                option = next((option for option, code in asked["criteria"].items() if code == target), None)
                return {option: chance, NONE: 1 - chance} if option else {NONE: 1.0}
            return {told: 0.9} if name.startswith("m") else {NONE: 0.9} if NONE in asked["criteria"] else {}
        transport = FakeTransport(rule)
        with scratch_database() as database:
            _knowledgebase(database)
            money = MoneyLink("staff", 2 if sheet is coded else None, None, (1,), ("rate_to_gbp", "rate_to_usd"), AS_OF)
            database.link_with(lambda _tables: RequestLinks({"staff": tuple(sheet["columns"])}, money=(money,)))
            _key, prepared, held, _spent = _with_transport(transport, lambda: TableQuery.workbook(question, tables, database))
        asked = [name for body in transport.bodies for name in body["questions"] if name in ("convert", "m00")]
        offered = [set(body["questions"]["convert"]["criteria"].values()) for body in transport.bodies if "convert" in body["questions"]]
        return held, asked, _names(prepared.catalog, prepared.catalog.tables[0].id), offered
    for question in ("what is the average salary", "who earns the most", "how many people are there"):
        assert wanted(plain, question)[:2] == (None, []), question
    held, asked, names, offered = wanted(plain, "what is the average salary in euros")
    assert (held.asked, held.sure, dict(held.said)) == ("EUR", True, {Col("t0", 1): CURRENCY_UNSAID}) and asked == ["convert", "m00"], (held, asked)
    assert names == plain["columns"] and offered[0] >= {"EUR", "GBP", "USD"}, "the euros its words name beside the two there are rates into"
    assert wanted(signed, "le salaire moyen en euros")[1][:1] == ["convert"], "the cells are in dollars: words no pattern holds may name another currency"
    assert wanted(coded, "salaire moyen")[1][:1] == ["convert"] and wanted(coded, "salaire moyen", chance=0.0)[:2] == (None, ["convert"])
    held, _asked, names, _offered = wanted(coded, "total salary in US dollars", "USD", told=CURRENCY_OWN)
    assert held.asked == "USD" and names == [*coded["columns"], f"Salary{ARROW}USD"], names
    held, _asked, names, offered = wanted(coded, "total salary in KWD", "KWD", told=CURRENCY_OWN)
    assert held.asked == "KWD" and "KWD" in offered[0] and names == coded["columns"], "no rate into it: the amounts stay as they are, and the answer's record says so"
    held = wanted(coded, "salary in US dollars", "USD", (CONVERT_OFFER + CONVERT_SURE) / 2, CURRENCY_OWN)[0]
    assert held.asked == "USD" and held.sure is False, "offered beside the amounts as they stand, and no answer is refused for it"
    print("  PASS  a currency is asked after where the question or the sheet shows one")


def test_a_table_tells_a_currency_by_its_codes_and_signs_whatever_its_headers_say() -> None:
    """The column of codes was the one headed "currency", and an amount was known by 21 English words of its header, so a sheet
    headed "Devise" or "Währung" gave no currency (engine/program/index.py codes_column, tells_a_currency). A column of one code
    alone says its lines' currency, and one cell in ten may hold another entry. Contrasts: a column of three letters that are no
    codes, a word in capitals in a column of words, and figures no sign or code stands by."""
    from engine.program.index import TableIndex
    from tests.test_program import _setup

    head = ["Artikel", "Betrag", "Währung"]
    index = lambda rows: TableIndex(_setup(rows)[1])     # noqa: E731
    assert index([head, ["Lampe", 40.0, "EUR"], ["Tisch", 75.0, "USD"]]).codes_column == 2
    one = index([head, ["Lampe", 40.0, "eur"], ["Tisch", 75.0, "eur"]])
    assert one.codes_column == 2 and one.currency_column is None, "one code is a currency, though it parts no figures"
    assert index([head, *[["Lampe", 40.0, "EUR"]] * 10, ["Tisch", 75.0, "offen"]]).codes_column == 2
    assert index([head, ["Lampe", 40.0, "EUR"], ["Tisch", 75.0, "offen"]]).codes_column is None
    assert index([head, ["Lampe", 40.0, "rot"], ["Tisch", 75.0, "neu"]]).codes_column is None
    for told in ([["Item", "Price (EUR)"], ["Lamp", 40.0], ["Desk", 75.0]], [["Item", "Preis €"], ["Lampe", 40.0], ["Tisch", 75.0]],
                 [["Item", "Price"], ["Lamp", "$40.00"], ["Desk", "$75.00"]], [["Item", "Price"], ["Lamp", 40.0], ["Desk", "¥7,500"]],
                 [["Prices in EUR", None], [None, None], ["Item", "Price"], ["Lamp", 40.0], ["Desk", 75.0]]):
        assert index(told).tells_a_currency, told
    for silent in ([["Item", "Price"], ["Lamp", 40.0], ["Desk", 75.0]], [["Developer", "Language", "Hours"], ["Ana", "PHP", 12.0], ["Ben", "Go", 20.0]]):
        assert not index(silent).tells_a_currency, silent
    print("  PASS  a table tells a currency by its codes and signs, whatever its headers say")


def test_a_requests_money_is_its_columns_of_numbers() -> None:
    """What a served request links as money (engine/knowledge_bridges.py request_links): every column of numbers, whatever its
    header says, with the column of its lines' codes, its first column of days and the rate columns there are; which of them are
    amounts the sheet is asked later, and no rate is read here. A measure whose currency the person stated is linked in it, by
    itself. Contrast: a table with no column of numbers links none."""
    from types import SimpleNamespace

    from engine.dataset_semantics import apply, synthetic_currency_column, validate_ops
    from engine.knowledge_bridges import KnowledgeBridgeMixin

    class Linker(KnowledgeBridgeMixin):
        words = {"exchange_rate": {"columns": ["currency_code", "date", "rate_to_usd", "rate_to_eur"]}}

        def __init__(self, database):
            self.held = database

        def _database(self):
            return self.held

        def ingest(self, tables, explicit_fks=()):
            return TableQuery.__new__(TableQuery).ingest(tables, explicit_fks=explicit_fks)

        def route(self, _table):
            return {}

        def _prepared(self, _table):
            return SimpleNamespace(nongeo={})

    def money(*sheets, stated=None):
        _use_fake_reader()
        tables = normalize_tables([{**sheet} for sheet in sheets])
        if stated:
            apply(tables, validate_ops([{"op": "set_measure_metadata", "table": tables[0]["name"], "column": stated[0], "metadata": {"currency": stated[1]},
                                         "basis": {"source": "conversation", "text": "The salaries are in dollars."}}], tables, attested=True))
            assert synthetic_currency_column(stated[0]) in tables[0]["columns"], tables[0]["columns"]
        with scratch_database() as database:
            database.load_rates = lambda *a: (_ for _ in ()).throw(AssertionError("no rate is read before a question wants a currency"))
            return _with_transport(FakeTransport(lambda *a: {}), lambda: Linker(database).request_links(tables, AS_OF)).money
    rates = ("rate_to_eur", "rate_to_usd")
    lines = {"name": "ventes", "columns": ["Client", "Montant", "Devise", "Payé le"],
             "rows": [["Ann", "100", "EUR", "2026-11-17"], ["Bob", "50", "JPY", "2026-11-18"], ["Cy", "75", "EUR", "2026-11-18"]]}
    names = {"name": "teams", "columns": ["Team", "City"], "rows": [["Reds", "Leeds"], ["Blues", "York"], ["Greens", "Hull"]]}
    assert money(lines, names) == (MoneyLink("ventes", 2, 3, (1,), rates, AS_OF),)
    staff = {"name": "staff", "columns": ["Employee", "Salary", "Bonus"], "rows": [["Ann", "52000", "300"], ["Bo", "47000", "150"], ["Cy", "39000", "80"]]}
    assert money(staff) == (MoneyLink("staff", None, None, (1, 2), rates, AS_OF),)
    assert money(staff, stated=("Salary", "USD")) == (MoneyLink("staff", None, None, (2,), rates, AS_OF), MoneyLink("staff", None, None, (1,), rates, AS_OF, code="USD"))
    print("  PASS  a request's money is its columns of numbers")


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
    names = [("value:t0.0=ann",), ("value:t1.0=ann",), ("value:t0.1=paris",)]
    sets = {"saa": 0.3, "sab": 0.3, "sac": 0.1, "none": 0.3}      # {t0.0=ann}, {t1.0=ann}, {t0.1=paris}, ...
    linked = linked_columns([Upload("t0", 0, "t1", 0)])
    marginal = value_set_scores({}, NamedSets(names), sets)
    joined = value_set_scores({}, NamedSets(names), sets, linked)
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


def test_a_figure_met_by_chance_restates_no_column() -> None:
    """A list of ids beside a tab of each id's figures by month: "Nov" held one figure, 80, and the line it stands on
    holds 80 under "Jul" too, so November was taken for July under another name and was no column of the list's tab: a
    year's total by function read there was short of it, unsaid (a help-forum workbook, 2026-12-25). Fewer than three
    different numbers restate only a column their own header names; three or more restate one under any name, as a
    text does ("Kyoto" beside the sheet's own City)."""
    _use_fake_reader()
    ids = {"name": "ids", "columns": ["ID", "Seen"], "rows": [["7", "yes"], ["9", "no"], ["12", "yes"], ["15", "no"], ["23", "yes"]]}
    months = {"name": "figures", "columns": ["ID", "Team", "Jan", "Jul", "Nov", "Copy"],
              "rows": [["7", "A", "10", "", "", ""], ["9", "B", "4", "31", "", "31"], ["12", "A", "", "80", "80", "80"], ["15", "B", "6", "12", "", "12"], ["23", "A", "9", "", "", ""]]}

    def reached(ids, months):
        tables = normalize_tables([ids, months])
        key = KeyLink("ids", "ID", 0, "figures", "ID", 0)
        links = RequestLinks({"ids": tuple(ids["columns"]), "figures": tuple(months["columns"])}, (), (), (key,), ())
        with scratch_database() as database:
            held, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
            _connected_key, connected = connected_workbook(held, plain, links, database.connection, None)
        return connected.catalog

    catalog = reached(ids, months)
    names = _names(catalog)
    assert f"ID{ARROW}Nov" in names, names
    assert _column(catalog, f"ID{ARROW}Nov")[1] == [None, None, 80.0, None, None]
    assert f"ID{ARROW}Copy" not in names, names          # three different numbers, each the one July holds
    named = {**ids, "columns": ["ID", "Nov"], "rows": [["7", ""], ["9", "3"], ["12", "80"], ["15", "5"], ["23", "2"]]}
    assert f"ID{ARROW}Nov" not in _names(reached(named, months)), "the lone figure under its own header is the column the list has"
    print("  PASS  a lone figure that equals another column's by chance is still a column of its own")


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


def test_a_column_the_loading_was_asked_of_is_as_sure_where_a_key_or_a_rate_brings_it() -> None:
    """How sure the loading's question was of what a column writes ("12.045" for 12,045; Column.sure) goes with its cells:
    another table that reads the column through a key, and the same amounts converted at a rate, rest on that reading as the
    column does (index.stated_probability). A column that says its numbers itself stays sure on both sides."""
    from engine.program.index import stated_probability
    from engine.program.language import Agg, Col
    from engine.program.names import SUM
    customers = {"name": "customers", "columns": ["Customer", "Tier", "Credit"], "rows": [[*row, cell] for row, cell in zip(CUSTOMERS["rows"], ("12.045", "18.230", "9.310", "11.900", "8.440"))]}
    orders = {**ORDERS, "rows": [[*row[:2], cell, row[3]] for row, cell in zip(ORDERS["rows"], ("1.100", "2.350", "200.000", "300.500", "1.010"))]}
    links = dataclasses.replace(_links(), columns={"orders": tuple(orders["columns"]), "customers": tuple(customers["columns"])})
    _use_fake_reader()
    transport = FakeTransport(lambda name, question, state: {"a": 0.9 if state["sheet"] == "orders" else 0.8} if "beside them" in state else {})
    with scratch_database() as database:
        _knowledgebase(database)
        key, plain = _with_transport(transport, lambda: prepared_workbook(_tables(customers, orders)))
        _key, connected = connected_workbook(key, plain, links, database.connection, "USD")
    catalog = connected.catalog
    names = _names(catalog)
    credit, amount, converted = (names.index(name) for name in (f"Customer{ARROW}Credit", "Amount", f"Amount{ARROW}USD"))
    assert catalog.table("t0").numbers[credit][:2] == [12045.0, 18230.0] and catalog.table("t0").numbers[amount][:2] == [1100.0, 2350.0], names
    assert catalog.unsure == {("t0", amount): 0.9, ("t0", credit): 0.8, ("t0", converted): 0.9, ("t1", 2): 0.8}, (names, catalog.unsure)
    assert [stated_probability(Agg(SUM, Col("t0", at), "t0"), catalog) for at in (credit, amount, converted)] == [0.8, 0.9, 0.9]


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


def test_a_link_is_placed_on_the_list_its_column_stands_in() -> None:
    """A tab that sets a box of totals, or a second list, beside its orders compiles to a table each, and a tab's links
    were placed on its last table alone: the orders lost their cities' countries, their customers' tiers and their
    currency (2026-12-25)."""
    more = [[f"{name} {n}", city, str(10 * n + 5), code] for n in range(1, 4) for name, city, code in (("Flo", "Paris", "EUR"), ("Gus", "Tokyo", "JPY"))]
    rows = [*ORDERS["rows"], *more]
    box = {2: ["Status", "Lines"], 3: ["Open", "3"], 4: ["Paid", "4"], 5: ["Late", "4"]}
    beside = {"name": "orders", "columns": [*ORDERS["columns"], "", "", ""], "rows": [[*row, "", *box.get(r, ["", ""])] for r, row in enumerate(rows, 2)]}
    customers = {**CUSTOMERS, "rows": [*CUSTOMERS["rows"], *[[row[0], "Gold"] for row in more]]}
    names = normalize_tables([beside])[0]["columns"]
    links = RequestLinks({"orders": tuple(names), "customers": tuple(CUSTOMERS["columns"])}, (PLACE,), (), (KEY,), (MONEY,))
    _key, plain, _ck, connected = _connected("USD", customers=customers, links=links, orders=beside)
    tables = {tuple(column.name for column in table.columns): table.id for table in plain.catalog.tables if table.tab == "orders"}
    own, other = tables[tuple(ORDERS["columns"])], tables[("Status", "Lines")]
    assert {f"City{ARROW}country", f"Customer{ARROW}Tier", f"Amount{ARROW}USD"} <= set(_names(connected.catalog, own)), _names(connected.catalog, own)
    assert _names(connected.catalog, other) == ["Status", "Lines"], "the list beside reaches nothing"
    # a column after a blank one is the compiled table's column of that place on the sheet, not of that number
    spaced = {"name": "orders", "columns": ["Customer", "", "City", "Amount", "Currency"], "rows": [[row[0], "", *row[1:]] for row in ORDERS["rows"]]}
    names = normalize_tables([spaced])[0]["columns"]
    place, money = dataclasses.replace(PLACE, position=2), dataclasses.replace(MONEY, currency=4, measures=(3,))
    links = RequestLinks({"orders": tuple(names), "customers": tuple(CUSTOMERS["columns"])}, (place,), (), (), (money,))
    _key, plain, _ck, connected = _connected("USD", links=links, orders=spaced)
    assert links_on(plain.catalog, links)[0] == Link("t0", 1, "City", "city", BRIDGE)
    countries, _numbers = _column(connected.catalog, f"City{ARROW}country")
    _texts, dollars = _column(connected.catalog, f"Amount{ARROW}USD")
    assert countries == ["France", "France", "Japan", "Japan", None] and [round(value, 2) for value in dollars] == [110.0, 55.0, 13.4, 20.1, 11.0], (countries, dollars)
    print("  PASS  a link is placed on the list its column stands in")


def test_a_link_finds_a_column_by_the_name_it_was_sent_under() -> None:
    """The web app's importer names the columns of a sheet whose header line it did not find "Column A", "Column B", and
    the request's links know them so, while the compiled orders are headed as the sheet heads them: looked for under
    the sheet's names, the City column's link was placed on nothing. A smaller table under the orders holds the same
    columns of the sheet and takes none of their links (2026-12-25)."""
    from engine.knowledge_bridges import dated_column
    dates = ["2026-11-17", "2026-11-18", "2026-11-17", "2026-11-18", "2026-11-17"]
    letters = [f"Column {letter}" for letter in "ABCDE"]
    sent = {"name": "orders", "columns": letters,
            "rows": [["Orders of the week", "", "", "", ""], [*ORDERS["columns"], "Placed"], *[[*row, day] for row, day in zip(ORDERS["rows"], dates)],
                     ["", "", "", "", ""], ["Status", "Lines", "", "", ""], ["Open", "3", "", "", ""], ["Paid", "2", "", "", ""]]}
    links = RequestLinks({"orders": tuple(letters), "customers": tuple(CUSTOMERS["columns"])}, (PLACE,), (), (KEY,), (dataclasses.replace(MONEY, date=4),))
    _key, plain, _ck, connected = _connected("USD", links=links, orders=sent)
    tables = {tuple(column.name for column in table.columns): table.id for table in plain.catalog.tables if table.tab == "orders"}
    own, under = tables[(*ORDERS["columns"], "Placed")], tables[("Status", "Lines")]
    assert [(link.table_id, link.position) for link in links_on(plain.catalog, links, "USD")] == [(own, 1), (own, 2), (own, 0)]
    assert {f"City{ARROW}country", f"Customer{ARROW}Tier", f"Amount{ARROW}USD"} <= set(_names(connected.catalog, own)), _names(connected.catalog, own)
    assert _names(connected.catalog, under) == ["Status", "Lines"]
    assert dated_column(plain.catalog, "orders", letters) == 4, "the column of days is found so too"
    # negative: a name of another column of the sheet's finds nothing there
    assert links_on(plain.catalog, dataclasses.replace(links, columns={**links.columns, "orders": ("Column B", "Column A", *letters[2:])})) == []
    print("  PASS  a link finds a column by the name it was sent under")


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
        if name == "m00":
            return {CURRENCY_OWN: 0.9}
        if name == "reading":
            return {next(option for option in question["criteria"] if option != NONE): 0.9}
        return {NONE: 0.9} if NONE in question["criteria"] else {}
    transport = FakeTransport(rule)
    from engine.currency_intent import CURRENCY_OWN
    from engine.program.language import Col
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
    wanted = selection.converts
    assert (wanted.asked, wanted.sure, dict(wanted.said), dict(wanted.days)) == ("USD", True, {Col("t0", 2): CURRENCY_OWN}, {"t0": None}), wanted
    called = [name for name, _ in states]
    assert called.count("convert") == 1 and called.count("m00") == 1, "the convert question and the sheet's currencies are asked once per request"
    assert called[0] == "convert", called
    headers = {column["header"] for name, state in states if name != "convert" for table in state.get("workbook", ())
               for column in table["columns"]}
    assert f"Amount{ARROW}USD" in headers and f"City{ARROW}country" in headers and f"Customer{ARROW}Tier" in headers, sorted(headers)
    convert_headers = {column["header"] for name, state in states if name == "convert" for table in state["workbook"] for column in table["columns"]}
    assert f"Amount{ARROW}USD" not in convert_headers and f"City{ARROW}country" in convert_headers
    assert selection.pool, "the connected workbook lists candidates"
    print("  PASS  select_query asks the currency first, once per request, and reads the connected workbook")


def _naming(table, column):
    """A service that says of each column it is asked about that its values name the rows of ``column`` of ``table``, where that
    is one of the options, and favours nothing else: no test asks the live one (2026-12-26: three did, and two failed when it
    answered nothing)."""
    return FakeTransport(lambda name, question, state: {option: 0.97 for option, said in question["criteria"].items() if said == f'column "{column}" of table "{table}"'})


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
        key, _prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
        links = _with_transport(_naming("customers", "Customer"), lambda: database.links(key, tables))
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
        links = _with_transport(_naming("customers", "Customer"), lambda: database.links(key, tables))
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


BUYERS = {"name": "buyers", "columns": ["Customer", "Name", "Region", "Tier"],
          "rows": [["K7", "Ann", "East", "Gold"], ["K7", "Ann", "West", "Silver"], ["K8", "Bob", "West", "Gold"], ["K9", "Cy", "East", "Bronze"],
                   ["K9", "Cy", "West", "Gold"]]}
SALES = {"name": "sales", "columns": ["Order", "Customer", "Region", "Amount"],
         "rows": [["A1", "K7", "East", "100"], ["A2", "K7", "West", "50"], ["A3", "K9", "East", "20"], ["A4", "K7", "East", "30"], ["A5", "K9", "West", "5"],
                  ["A6", "K8", "West", "70"], ["A7", None, "West", "1"], ["A8", "K8", "West", "8"]]}


def test_a_key_of_two_columns_reaches_the_line_both_name() -> None:
    """The generated sweep over linked tabs, 2026-12-25: a workbook of orders by region lists its customers once a region
    they buy in, so no column of theirs named a line, the tabs were not linked, and "the names of the 3 customers who
    spent the most in the West region" were three ids. A line reaches the line of the other table that its cells in both
    columns name (engine/relations.py paired_keys), and the combined sheet shows both beside it. A line with a blank in
    one of them, or naming a pair the other table has no line of, reaches nothing."""
    from engine.prepared import link_tables
    from engine.program.language import Agg, Col, Equals
    from engine.program.names import SUM

    _use_fake_reader()
    tables = normalize_tables([SALES, BUYERS])

    def connected(links=None):
        with scratch_database() as database:
            link_tables(database, TableQuery(), None)
            key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
            found = database.links(key, tables)
            links = links or found
            return links, links_on(plain.catalog, links), connected_workbook(key, plain, links, database.connection, None)[1].catalog

    links, placed, catalog = connected()
    mapping = mapping_name("sales", "Customer", "buyers", "Customer")
    assert links.keys == (KeyLink("sales", "Customer", 1, "buyers", "Customer", 0, mapping, ((2, 2),)),), links.keys
    assert placed == [Upload("t0", 1, "t1", 0, mapping, ((2, 2),))], placed
    assert linked_columns(placed) == {("t0.1", "t1.0"), ("t1.0", "t0.1"), ("t0.2", "t1.2"), ("t1.2", "t0.2")}
    assert _names(catalog) == [*SALES["columns"], f"Customer{ARROW}Name", f"Customer{ARROW}Tier"], "the region is the orders' own"
    assert _column(catalog, f"Customer{ARROW}Tier")[0] == ["Gold", "Silver", "Bronze", "Gold", "Gold", "Gold", None, "Gold"]
    tier = _names(catalog).index(f"Customer{ARROW}Tier")
    record = _trail_record(catalog, Agg(SUM, Col("t0", 3), "t0", (Equals(Col("t0", tier), "gold"),)))
    headers, rows = _sheet(record["views"][0])
    assert headers == [("sales", "Order"), ("sales", "Customer"), ("buyers", "Customer"), ("buyers", "Name"), ("buyers", "Tier"), ("buyers", "Region"),
                       ("sales", "Region"), ("sales", "Amount")], headers
    assert rows[:3] == [["A1", "K7", "K7", "Ann", "Gold", "East", "East", "100"], ["A2", "K7", "K7", "Ann", "Silver", "West", "West", "50"],
                        ["A3", "K9", "K9", "Cy", "Bronze", "East", "East", "20"]], rows
    assert rows[6] == ["A7", None, None, None, None, None, "West", "1"] and _sheet(record["views"][-1])[1] == [[213]], record["views"][-1]
    # negative: read by the customer alone the key names two lines and reaches none; a key one of whose columns the workbook does not hold is none
    alone = dataclasses.replace(links, keys=(dataclasses.replace(links.keys[0], beside=()),))
    assert _names(connected(alone)[2]) == SALES["columns"]
    unheld = dataclasses.replace(links, keys=(dataclasses.replace(links.keys[0], beside=((9, 2),)),))
    assert connected(unheld)[1] == []
    # a pair the buyers have no line of reaches nothing, nor does a blank region the buyers' own blank one
    given = dataclasses.replace(links, keys=(dataclasses.replace(links.keys[0], mapping=""),))
    tables = normalize_tables([{**SALES, "rows": [*SALES["rows"], ["A9", "K8", "East", "3"], ["A10", "K8", None, "4"]]},
                               {**BUYERS, "rows": [*BUYERS["rows"], ["K8", "Bob", None, "Lost"]]}])
    assert _column(connected(given)[2], f"Customer{ARROW}Name")[0][-3:] == ["Bob", None, None]
    # the further column is the orders' own, two numbers under a header written another way
    def numbered(table):
        return {**table, "rows": [[{"East": "1", "West": "2"}.get(cell, cell) for cell in row] for row in table["rows"]]}
    tables = normalize_tables([numbered(SALES), {**numbered(BUYERS), "columns": ["Customer", "Name", "RE-GION", "Tier"]}])
    links, _placed, catalog = connected()
    assert links.keys[0].beside == ((2, 2),) and _names(catalog) == [*SALES["columns"], f"Customer{ARROW}Name", f"Customer{ARROW}Tier"], _names(catalog)
    print("  PASS  a key of two columns reaches the line both of them name, its combined sheet showing both")


def test_a_rate_by_currency_and_month_is_no_currencys_one_rate() -> None:
    """A sheet's own rates are read by the currency alone (engine/knowledge_bridges.py sheet_rates): where they stand a
    line a currency and month, a key of both, a currency has no one rate, and its first month's would be every month's."""
    from engine.knowledge_bridges import sheet_rates

    orders = {"name": "orders", "columns": ["Amount", "Currency", "Month"], "rows": [[10, "EUR", "May"], [20, "EUR", "June"], [5, "GBP", "May"]]}
    rates = {"name": "rates", "columns": ["Currency", "Month", "rate_to_usd"], "rows": [["EUR", "May", "1.08"], ["EUR", "June", "1.1"], ["GBP", "May", "1.27"]]}
    tab = {"orders": "orders", "rates": "rates"}
    by_currency = KeyLink("orders", "Currency", 1, "rates", "Currency", 0)
    by_month = dataclasses.replace(by_currency, beside=((2, 1),))
    assert sheet_rates([orders, rates], tab, (by_month,), "orders", 1) == ()
    assert sheet_rates([orders, rates], tab, (by_currency,), "orders", 1) == (("USD", (("EUR", "1.08"), ("GBP", "1.27"))),)
    print("  PASS  rates that stand a line a currency and month are no currency's one rate")


def test_a_column_is_one_keys() -> None:
    """A column declared a key within its own table and found to key another (Spider's musical declares actor.Musical_ID
    -> actor.Actor_ID, and its values are the musicals') held one mapping for both: the second took the first one's
    table, and reading the first failed every question on the workbook ("no such table", 2026-12-25). The found key,
    which stands beside a declared one only where the key head cannot weigh the declared one (engine/relations.py
    relate), is the column's."""
    from engine.prepared import link_tables

    actors = {"name": "actor", "columns": ["Actor_ID", "Name", "Musical_ID"], "rows": [[n, f"Person {n}", at] for n, at in enumerate((1, 2, 1, 3, 4, 5), 1)]}
    musicals = {"name": "musical", "columns": ["Musical_ID", "Title"], "rows": [[n, f"Show {n}"] for n in range(1, 7)]}
    within = {"from_table": "actor", "from_col": "Musical_ID", "to_table": "actor", "to_col": "Actor_ID"}
    into = {"from_table": "actor", "from_col": "Musical_ID", "to_table": "musical", "to_col": "Musical_ID"}
    _use_fake_reader()
    tables = normalize_tables([actors, musicals])
    with scratch_database() as database:
        link_tables(database, TableQuery(), [within, into])
        key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(tables))
        links = _with_transport(FakeTransport(lambda *a: {}), lambda: database.links(key, tables))
        catalog = connected_workbook(key, plain, links, database.connection, None)[1].catalog
    assert links.keys == (KeyLink("actor", "Musical_ID", 2, "musical", "Musical_ID", 0, mapping_name("actor", "Musical_ID", "musical", "Musical_ID")),), links.keys
    assert _column(catalog, f"Musical_ID{ARROW}Title")[0] == ["Show 1", "Show 2", "Show 1", "Show 3", "Show 4", "Show 5"]
    print("  PASS  a column declared and found to be a key is the found key's")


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


def test_the_retry_is_told_the_currency_a_columns_amounts_state() -> None:
    """Of two tabs, one in dollars and one in euros, "how much more did Boston spend than Madrid?" was the dollars less the euros,
    likely correct: the retry's query was written over two columns named "Spent" that said nothing of their currencies (made-up
    sheets, 2026-12-29). A column whose amounts state one says it in its name (engine/retry.py workbook_tables). Contrasts: a header
    that names its currency already, and columns no one states one of, go by their names alone."""
    from engine.retry import workbook_tables
    boston, madrid = ({"name": name, "columns": ["Category", "Spent"], "rows": [[what, f"{sign}{amount}"] for what, amount in (("Travel", 1840), ("Rent", 5200), ("Meals", 615))]} for name, sign in (("Boston", "$"), ("Madrid", "€")))

    def names(*tabs):
        _use_fake_reader()
        return [table["columns"] for table in workbook_tables(_with_transport(FakeTransport(_marks_read(CODE_OF)), lambda: prepared_workbook(normalize_tables(list(tabs))))[1].catalog)]
    assert names(boston, madrid) == [["Category", "Spent (USD)"], ["Category", "Spent (EUR)"]]
    assert names(boston, {**boston, "name": "Austin"}) == [["Category", "Spent"], ["Category", "Spent"]], "both in dollars: nothing to tell apart"
    assert names({"name": "bills", "columns": ["Bill", "Fee (USD)", "Tax"], "rows": [["b1", "5", "1"], ["b2", "7", "2"], ["b3", "9", "3"]]}) == [["Bill", "Fee (USD)", "Tax"]]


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


def _served_record(catalog, program, ran=None):
    """A decided reading's record as serving leaves it (engine/tables.py _run_member): its trail run (``ran``, where it
    has run), and the Result overlaid with the answer's own columns and rows (engine/sql_rank.py PoolSelection.shown,
    columns and order)."""
    from engine.deterministic.service import overlay_result
    from engine.numeric import wire_rows
    from engine.program.execute import answer_order, answered, displayed
    from engine.program.output import answer_columns

    result, tables = ran or _trail_run(catalog, program)
    shown = result.output_rows()
    columns = list(shown[0]) if shown else []
    rows = answered(program, displayed(program, [tuple(row.get(column) for column in columns) for row in shown], tables), catalog)
    record = copy.deepcopy(result.record())
    overlay_result(record, list(answer_columns(program, catalog)), wire_rows(rows), answer_order(program))
    return record


def _sheet(view):
    """A sheet's (table chip, header) per column and its rows, as the workspace draws them (tests/test_datasets.py)."""
    from tests.test_datasets import _header

    provenance = view.get("column_provenance") or []
    return [_header(column, provenance[i] if i < len(provenance) else None) for i, column in enumerate(view["columns"])], view["rows"]


def test_a_trail_writes_a_time_and_a_day_without_a_year_as_the_sheet_does() -> None:
    """A timesheet's trail kept the shifts "where Hours < 4.5" and showed the longest as 8.083333333333334 beside its 8:05,
    and the steps of a season's races stood in the year 2001, in which nothing of the sheet is (made-up sheets,
    2026-12-25). A figure that is a value of a column's own kind, and a literal it is held against, is written as the
    column's cells are (engine/tables.py StoreNames.value, engine/deterministic/service.py _figures). Contrastive: a
    count and a total of kilometres are plain numbers."""
    from engine.program.catalog import Catalog
    from engine.program.language import Agg, Breakdown, Col, Compare, DateOf, Equals, InPeriod, PeriodSpan, Rank
    from engine.program.names import COUNT, ENTITY_LINE, GRAIN_MONTH, HIGHEST, LT, MAX, MIN, SUM
    from engine.sheet import TimesRead, compile_workbook, workbook_from_json
    from engine.sheet.names import IN_HOURS, OF_DAY

    def held(rows, **read):
        return Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]}), **read))
    shifts = held([["Name", "Began", "Hours"], ["Ana", "8:55", "8:05"], ["Ben", "9:10", "7:55"], ["Cy", "22:00", "3:40"], ["Ana", "13:05", "3:55"], ["Ben", "8:15", "4:15"]],
                  times={"Sheet1": {2: TimesRead(OF_DAY), 3: TimesRead(IN_HOURS)}})
    races = held([["Date", "Race", "Km"], ["February 21", "Elm", 10.0], ["May 9", "Stow", 21.0], ["May 30†", "Mill", 5.0], ["August 16", "Gorse", 12.0]],
                 typed={"February 21": "--02-21", "May 9": "--05-09", "May 30†": "--05-30", "August 16": "--08-16"})
    shift, race = shifts.tables[0].id, races.tables[0].id
    hours, when = Col(shift, 2), Col(race, 0)
    shown = lambda catalog, program: [(view["label"], view["rows"]) for view in _trail_record(catalog, program)["views"]]     # noqa: E731
    (kept, lines), (_total, total) = shown(shifts, Agg(SUM, hours, shift, (Compare(hours, LT, 4.5),)))
    assert kept == "where Hours < 4:30" and [row[2] for row in lines] == ["3:40", "3:55", "4:15"] and total == [["11:50"]], (kept, lines, total)
    assert shown(shifts, Rank(ENTITY_LINE, shift, HIGHEST, (), hours, shown=(Col(shift, 0),)))[-1][1] == [["Ana", "8:05"]]
    months = shown(races, Breakdown(COUNT, None, race, (when,), grain=GRAIN_MONTH))
    assert months[-1][1] == [["February", 1], ["May", 2], ["August", 1]], months
    (kept, _lines), (_count, count) = shown(races, Agg(COUNT, None, race, (InPeriod(when, PeriodSpan("range", "0001-01-01", "2001-05-31")),)))
    assert kept == "where Date <= May 31" and count == [[3]], (kept, count)
    assert shown(races, Rank(ENTITY_LINE, race, HIGHEST, (), DateOf(when), shown=(Col(race, 1),)))[-1][1] == [["Gorse", "August 16"]]
    assert shown(races, Agg(SUM, Col(race, 2), race))[-1][1] == [[48]]
    batches, upload = _sheet_of("Batches", [["Batch", "Made", "Kind", "Units"], ["b0", "Mar 2025", "x", 3.0], ["b1", "Dec 2025", "y", 4.0], ["b2", "Jul 2025", "x", 5.0], ["b3", "Oct 2024", "y", 6.0]],
                                typed={"Mar 2025": "2025-03", "Dec 2025": "2025-12", "Jul 2025": "2025-07", "Oct 2024": "2024-10"})
    b = batches.tables[0].id
    made, kind = Col(b, 1), Col(b, 2)
    for program, held in ((Agg(MAX, DateOf(made), b), [["Dec 2025"]]), (Agg(MIN, DateOf(made), b, (Equals(kind, "x"),)), [["Mar 2025"]]),
                          (Breakdown(MAX, DateOf(made), b, (kind,)), [["x", "Jul 2025"], ["y", "Dec 2025"]]),
                          (Rank(ENTITY_LINE, b, HIGHEST, (), DateOf(made), shown=(Col(b, 0),)), [["b1", "Dec 2025"]])):
        broken, views, _checked = _told_of(batches, program, [upload])
        assert not broken and views[-1]["rows"] == held, (program, broken, views[-1])     # a month's cell, never the first day it is read as
    broken, _views, _checked = _told_of(batches, Agg(MAX, DateOf(made), b), [upload], lambda views: views[-1]["rows"][0].__setitem__(0, "Jul 2025"))
    assert broken, "another month than the latest passed"
    print("  PASS  a trail writes a time, a month and a day without a year as the sheet does")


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
    assert intact["deterministic"]["owed"] == {"stages": ["lookup", "rates", "calculated"], "combined": [], "arranged": [], "filters": 1}, intact["deterministic"]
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
    assert combined["deterministic"]["owed"] == {"stages": [], "combined": ["customers"], "arranged": [], "filters": 1}, combined["deterministic"]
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
        # one figure met by chance restates no column (connected.py _restates): Points is then the customers' own, read as any
        assert catalog.restated == ({("t0", position, "t1"): (0, 2)} if points[0] else {}), catalog.restated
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
    from engine.program.names import COUNT, EVERY, GT, SUM, VERSUS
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
    assert absent["label"] == "whose Customer is on no line of orders where City = 'Paris' and Customer is not empty", absent["label"]
    assert not any(view["op"] == "select" and not view["is_output"] for view in views), [(view["op"], view["label"]) for view in views]
    # an absence that holds the other tab's lines to no condition ("how many customers has never ordered") names that tab,
    # where its step read "absent 1" (2026-12-25); the lines' own conditions are kept before it, so a yes or no over no
    # line left still shows them; and a check that every line is on one of the other tab reads the count at 0
    gold = (Equals(Col("t1", 1), "gold"),)
    for program, steps in (
            (Agg(COUNT, None, "t1", absent=Absent(key, customer)), [("anti_join", "whose Customer is on no line of orders"), ("group_agg", "count")]),
            (Check(EVERY, Agg(COUNT, None, "t1", gold, absent=Absent(key, customer))),
             [("filter", "where Tier = 'Gold' and Customer is not empty"), ("anti_join", "whose Customer is on no line of orders"), ("group_agg", "count"), ("convert", "calculated"), ("select", "result")]),
            (Agg(SUM, amount, "t0", absent=Absent(customer, customer, (Equals(city, "paris"),))),
             [("filter", "where City = 'Paris' and Customer is not empty"), ("anti_join", "whose Customer is on no line where City = 'Paris' and Customer is not empty"), ("group_agg", "total")])):
        views = _trail_record(catalog, program)["views"]
        served = {"views": views, "deterministic": {"owed": owed(program, catalog)}}
        assert sheet_contract(served, [ORDERS, CUSTOMERS]) == [], sheet_contract(served, [ORDERS, CUSTOMERS])
        assert [(view["op"], view["label"]) for view in views] == steps, [(view["op"], view["label"]) for view in views]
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


# The engine's own words a sheet must never show a person: a store column (`_t0__c3_f`, `_a0__c1_t`, `c6_w`, `c2_was`), a
# plan's name (`value`, `value_1`, `key_0`, "1 top results"), an anchor's (`anchor_1`), a function only the plan calls, SQL's spelling
_ENGINE_WORDS = re.compile(r"\b[at]\d+_|_c\d+|\bc\d+_[a-z]+\b|LIKE|(?<!\d)%(?! of\b)|\bvalue_\d|\b\d+ (value|result|results|top results|crossed)\b"
                           r"|anchor|held_|_role|IS (NOT )?NULL|\bkey_\d|year_month\(|blank_zero|__|\bNULL\b|\bvalue\b")


def _census():
    """(catalog, the uploads, [(title, program)]): every condition, as a count and as a listing, and every program form
    that reads one, on an events table whose Notes are prose (catalog.PROSE_WORDS) and a desks table of two bands, each
    over its lines and a subtotal, as the decoder offers each."""
    from engine.program import names as N
    from engine.program.language import (Absent, Across, Agg, Between, Breakdown, Calc, Check, Col, Compare, CompareColumns, CompareLength, CompareLine, CompareOwn,
                                         Contains, DateOf, Either, Equals, Groups, InPeriod, InSection, InYears, IsBlank, IsNumber, LineOrder,
                                         Named, NotEquals, OneOf, OnLine, PercentOf, PeriodSpan, Rank, RowArithmetic, SECTION, Show, Size, Stated, Taken, Words)
    from engine.program.index import index_of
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
    # who speaks what: a column whose cells list several things
    staff = {"name": "staff", "columns": ["Person", "Languages", "Team", "Pay"],
             "rows": [["Ed", "English, French", "Red", "31"], ["Fay", "English", "Blue", "45"], ["Gil", "French, German and English", "Red", "28"], ["Hal", "German", "Blue", "39"],
                      ["Ida", "", "Red", "50"], ["Jo", "Spanish, French", "Red", "24"], ["Kim", "English, German", "Blue", "61"]]}
    _use_fake_reader()
    # trips by their moments and their miles: a time between two moments of a line, a quantity and a figure in a unit the column does not count in (2026-12-25)
    trips = {"name": "trips", "columns": ["Trip", "Start", "End", "Miles", "Zone", "End zone"],
             "rows": [["a", "2024-01-05 23:50:00", "2024-01-06 00:20:30", "2.5", "north", "north"], ["b", "2024-01-05 08:00:00", "2024-01-05 09:30:00", "10", "south", "north"],
                      ["c", "2024-01-06 08:00:00", "2024-01-06 08:12:00", "3", "north", "south"], ["d", "2024-01-07 10:00:00", "2024-01-09 11:00:00", "100", "south", "South"], ["e", "2024-01-07 10:00:00", "", "7", "south", ""]]}
    # shares in percent and lengths of time (2026-12-26)
    calls = {"name": "calls", "columns": ["Call", "Agent", "Took", "Discount"],
             "rows": [["k1", "Dana", "0:04:00", "5%"], ["k2", "Ravi", "0:05:00", "10%"], ["k3", "Dana", "0:12:30", "12.5%"], ["k4", "Ravi", "0:31:10", "30%"], ["k5", "Dana", "1:10:00", "41%"], ["k6", "Ravi", "", ""]]}
    # rates a column holds, one column's over another's on each line (2026-12-28)
    sends = {"name": "sends", "columns": ["Send", "List", "Sent", "Opened", "Open rate", "Clicked", "Click rate"],
             "rows": [["Jan", "Members", "8200", "3280", "40.0%", "410", "5.0%"], ["Nudge", "Members", "640", "448", "70.0%", "160", "25.0%"], ["Intro", "Leads", "15200", "2736", "18.0%", "456", "3.0%"],
                      ["Beta", "Leads", "300", "171", "57.0%", "54", "18.0%"], ["Launch", "Partners", "1240", "682", "55.0%", "124", "10.0%"], ["Holiday", "Partners", "1200", "384", "32.0%", "24", "2.0%"]]}
    _key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(normalize_tables([events, desks, tickets, trips, staff, calls, sends])))
    catalog = plain.catalog
    assert [len(held or ()) for held in catalog.table("t4").items(1)] == [2, 1, 3, 1, 0, 2, 2], catalog.table("t4").items(1)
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
    # a multiple of a named line's figure, the cells that name nothing, none of two numbers, a word a cell opens with, and
    # an amount below zero stated by its size or as it is (2026-12-25)
    conditions |= {
        "above twice Di's": CompareLine(score, N.GT, name, "di", factor=2), "blank or n/a": Either(IsBlank(C["Mixed"]), Equals(C["Mixed"], "n/a")),
        "blank or a text that says none": Either(IsBlank(C["Mixed"]), OneOf(C["Mixed"], ("n/a", "x"))), "none of two numbers": NotEquals(score, 4.0, (7.0,)),
        "opens with": Contains(C["Notes"], "a", N.OPENS), "not opens with": Contains(C["Notes"], "a", N.OPENS, negated=True),
        "more than 1 below zero": Compare(score, N.LT, -1.0, N.SIZE_BELOW), "less than 1 below zero": Compare(score, N.GT, -1.0, N.SIZE_BELOW),
        "lower by 1 or more": Compare(score, N.LE, -1.0, N.FIGURE_BELOW), "1 to 5 below zero": Between(score, -5.0, -1.0, below=N.SIZE_BELOW),
    }
    conditions["in a night"] = InHours(C["Seen"], start=18, end=9)     # over midnight (2026-12-25)
    conditions["in months of any year"] = InPeriod(C["Day"], PeriodSpan(P_MONTH, several=(1, 2, 12)))
    conditions["one of several numbers"] = OneOf(C["Score"], (2.0, 6.0, 9.0))
    notes = C["Notes"]     # a text as words of its own, never inside a longer word (2026-12-25)
    conditions |= {
        "a word": Contains(notes, "one", "word"), "two words": Contains(notes, "longer note", "word"), "a first word": Contains(notes, "a", "first word"),
        "a last word": Contains(notes, "here", "last word"), "not a word": Contains(notes, "here", "word", negated=True),
        "not a first word": Contains(notes, "a", "first word", negated=True), "not a last word": Contains(notes, "one", "last word", negated=True),
        "either word": Either(Contains(notes, "enough", "word"), Contains(notes, "short", "word")),
        "a word without another": Both(Contains(notes, "note", "word"), Contains(notes, "a", "word", negated=True))}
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
        ("total to the nearest ten", Stated(Agg(N.SUM, score, "t0"), places=-1)),
        ("total to a whole number", Stated(Agg(N.SUM, score, "t0"), places=0)),
        ("total in billions", Stated(Agg(N.SUM, score, "t0"), power=9, places=2)),
        ("total of millions, in billions", Stated(Agg(N.SUM, score, "t0"), power=9, unit=6)),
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
        ("number of names with no score above 5", Agg(N.COUNT_DISTINCT, name, "t0", absent=Absent(name, name, (Compare(score, N.GT, 5),)))),
        ("total bonus in 2024 of the names with no score above 5", Agg(N.SUM, bonus, "t0", (in_2024,), absent=Absent(name, name, (Compare(score, N.GT, 5),)))),
        ("number of names on no ticket", Agg(N.COUNT, None, "t0", absent=Absent(name, Col("t2", 0)))),
        ("names in 2024 on no ticket", Show("t0", (name, C["Day"]), (in_2024,), listing=True, absent=Absent(name, Col("t2", 0)))),
        ("any name in 2024 on no ticket", Check(N.ANY, Agg(N.COUNT, None, "t0", (in_2024,), absent=Absent(name, Col("t2", 0))))),
        ("every name on a ticket", Check(N.EVERY, Agg(N.COUNT, None, "t0", absent=Absent(name, Col("t2", 0))))),
        ("top by size", Rank(N.ENTITY_LINE, "t0", measure=RowArithmetic(bonus, "-", score), shown=(name,), by_size=True)),
        ("top in 2024", Rank(N.ENTITY_LINE, "t0", where=(in_2024,), measure=score, shown=(name, C["Day"]))),
        ("two top groups", Rank(N.ENTITY_GROUP, "t0", key=name, function=N.AVG, measure=score, count=2)),
        ("group by size", Rank(N.ENTITY_GROUP, "t0", key=name, function=N.SUM, measure=RowArithmetic(bonus, "-", score), by_size=True)),
        ("ratio", Calc(Agg(N.SUM, score, "t0"), N.OVER, Agg(N.SUM, bonus, "t0"))),
        ("ratio of two units, in full", Calc(Agg(N.SUM, score, "t0"), N.OVER, Agg(N.SUM, bonus, "t0"), powers=(3, 0))),
        ("difference of two units, in full", Calc(Agg(N.SUM, score, "t0"), N.MINUS, Agg(N.SUM, bonus, "t0"), powers=(6, 3))),
        ("line with the highest ratio of two units", Rank(N.ENTITY_LINE, "t0", N.HIGHEST, (), RowArithmetic(score, N.OVER, bonus, powers=(0, 3)), (name,))),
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
        ("average across bob's cells", Agg(N.AVG, Across((score, bonus)), "t0", (Equals(name, "bob"),), cells=True)),     # each cell beside its line (2026-12-25)
        ("sum of first three", Agg(N.SUM, score, "t0", taken=Taken(N.FIRST, 3))),
        ("count of last three above 5", Agg(N.COUNT, None, "t0", (Compare(score, N.GT, 5),), taken=Taken(N.LAST, 3))),
        ("sum of the three highest scores", Agg(N.SUM, score, "t0", taken=Taken(N.HIGHEST, 3))),
        ("average of the two lowest bonuses above 1", Agg(N.AVG, bonus, "t0", (Compare(score, N.GT, 1),), taken=Taken(N.LOWEST, 2))),
        ("sum of the three highest mixed", Agg(N.SUM, C["Mixed"], "t0", taken=Taken(N.HIGHEST, 3))),
        ("average score of the two latest days", Agg(N.AVG, score, "t0", taken=Taken(N.HIGHEST, 2, C["Day"]))),
        ("total bonus of the two earliest seen above 1", Agg(N.SUM, bonus, "t0", (Compare(score, N.GT, 1),), taken=Taken(N.LOWEST, 2, C["Seen"]))),
        ("highest score of the three lowest bonuses", Agg(N.MAX, score, "t0", taken=Taken(N.LOWEST, 3, bonus))),
        ("top line by score", Rank(N.ENTITY_LINE, "t0", measure=score, shown=(name,))),
        ("every line by score", Rank(N.ENTITY_LINE, "t0", measure=score, shown=(name,), every=True)),
        ("every line of 2024 by bonus, the lowest first", Rank(N.ENTITY_LINE, "t0", N.LOWEST, (in_2024,), measure=bonus, shown=(name, C["Day"]), every=True)),
        ("every line by day, the latest first", Rank(N.ENTITY_LINE, "t0", measure=DateOf(C["Day"]), shown=(name,), every=True)),
        ("every name by its total score", Rank(N.ENTITY_GROUP, "t0", key=name, function=N.SUM, measure=score, every=True)),
        ("every currency by its number of lines, the fewest first", Rank(N.ENTITY_GROUP, "t1", N.LOWEST, key=D["Currency"], function=N.COUNT, every=True)),
        ("every month by its events", Rank(N.ENTITY_GROUP, "t0", key=C["Day"], function=N.COUNT, grain=N.GRAIN_MONTH, every=True)),
        ("each of score and bonus by its total", Rank(N.ENTITY_PEER, "t0", peers=(score.position, bonus.position), every=True)),
        ("the names, a to z", Show("t0", (name,), listing=True, order=N.LOWEST)),
        ("the days, the latest first", Show("t0", (C["Day"],), listing=True, order=N.HIGHEST)),
        ("the times seen", Show("t0", (C["Seen"],), listing=True, timed=(C["Seen"],))),     # a list that tells its days' times (2026-12-26)
        ("names and the times seen in 2024, the latest first", Show("t0", (C["Seen"], name), (in_2024,), listing=True, timed=(C["Seen"],), order=N.HIGHEST)),
        ("every column by score", Show("t0", tuple(C.values()), listing=True, every=True, order=N.HIGHEST, by=score)),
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
        ("peer with most for bob", Rank(N.ENTITY_PEER, "t0", where=(Equals(name, "bob"),), peers=(score.position, bonus.position))),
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
        ("name with the highest average score of those on more than one line", Rank(N.ENTITY_GROUP, "t0", key=name, function=N.AVG, measure=score, kept=Groups("t0", name, N.KEPT_REPEATED))),
        ("two currencies by lines of those totalling above 1", Rank(N.ENTITY_GROUP, "t1", N.LOWEST, key=D["Currency"], function=N.COUNT, count=2, kept=Groups("t1", D["Currency"], N.SUM, (), amount, N.GT, 1))),
        ("name with the fewest lines in 2024 of those on at least 1", Rank(N.ENTITY_GROUP, "t0", N.LOWEST, (in_2024,), key=name, function=N.COUNT, kept=Groups("t0", name, N.COUNT, (in_2024,), None, N.GE, 1))),
        # a group's own figure against one over all the lines, or against the average group's (2026-12-25)
        ("names with more than a fifth of the total score", Groups("t0", name, N.SUM, (), score, N.GT, 0.2, listing=True, share=True)),
        # each thing a column of the lines names read once (2026-12-30): in one figure, in each group's, in the one a group is ranked or kept by
        ("average amount, each currency once", Agg(N.AVG, amount, "t1", once=D["Currency"])),
        ("total and average amount by desk, each currency once", Breakdown(N.SUM, amount, "t1", keys=(D["Desk"],), also=((N.AVG, amount),), once=D["Currency"])),
        ("desk with the highest average amount, each currency once", Rank(N.ENTITY_GROUP, "t1", key=D["Desk"], function=N.AVG, measure=amount, once=D["Currency"])),
        ("desks by total above 2, each currency once", Groups("t1", D["Desk"], N.SUM, (), amount, N.GT, 2, listing=True, once=D["Currency"])),
        ("number of years with more than 15% of the lines", Groups("t0", C["Year"], N.COUNT, (), None, N.GT, 0.15, share=True)),
        ("name with the lowest average bonus of those with more than a fifth of the total score",
         Rank(N.ENTITY_GROUP, "t0", N.LOWEST, key=name, function=N.AVG, measure=bonus, kept=Groups("t0", name, N.SUM, (), score, N.GT, 0.2, share=True))),
        ("names above the overall average", Groups("t0", name, N.KEPT_OVERALL, (), score, N.GT, listing=True)),
        ("number of names above the overall average in 2024", Groups("t0", name, N.KEPT_OVERALL, (in_2024,), score, N.GT)),
        ("names above the average name's total", Groups("t0", name, N.KEPT_AVERAGE, (), score, N.GT, listing=True)),
        ("currencies on more lines than the average currency", Groups("t1", D["Currency"], N.KEPT_AVERAGE, (), None, N.GT, listing=True)),
        ("any name below the average name's total", Check(N.ANY, Groups("t0", name, N.KEPT_AVERAGE, (), score, N.LT))),
        ("currencies on exactly one line", Groups("t1", D["Currency"], N.KEPT_SINGLE, listing=True)),
        ("months of more than one line", Groups("t0", C["Day"], N.COUNT, (), None, N.GT, 1, listing=True, grain=N.GRAIN_MONTH)),
        ("quarters scoring above 10", Groups("t0", C["Day"], N.SUM, (), score, N.GT, 10, grain=N.GRAIN_QUARTER)),
        ("days of the week scoring above 6 on average in 2024", Groups("t0", C["Day"], N.AVG, (in_2024,), score, N.GT, 6, listing=True, grain=N.GRAIN_WEEKDAY)),
        ("any week of more than one line", Check(N.ANY, Groups("t0", C["Day"], N.COUNT, (), None, N.GT, 1, grain=N.GRAIN_WEEK))),
        ("years scoring above 5, each with whose it is", Groups("t0", C["Year"], N.SUM, (), score, N.GT, 5, listing=True, named=name)),
        ("names on a line of every year", Groups("t0", name, N.KEPT_STANDS, (), C["Year"], listing=True)),
        ("number of names on a line of both 2019 and 2020", Groups("t0", name, N.KEPT_STANDS, (OneOf(C["Year"], ("2019", "2020")),), C["Year"])),
        ("Bob on a line of every year", Check(N.ANY, Groups("t0", name, N.KEPT_STANDS, (Equals(name, "bob"),), C["Year"]))),
        ("number of names whose total is less than 10 below zero", Groups("t0", name, N.SUM, (), score, N.GT, -10.0, below=N.SIZE_BELOW)),
        ("a loss of more than 2 in all", Check(N.VERSUS, Agg(N.SUM, RowArithmetic(score, "-", bonus), "t0"), N.LT, -2.0, below=N.SIZE_BELOW)),
        ("place of bob by score", Rank(N.ENTITY_LINE, "t0", measure=score, place=Named(name, "bob"))),
        ("place of usd by total", Rank(N.ENTITY_GROUP, "t1", key=D["Currency"], function=N.SUM, measure=amount, place=Named(D["Currency"], "usd"))),
        ("place of eur by count", Rank(N.ENTITY_GROUP, "t1", key=D["Currency"], function=N.COUNT, place=Named(D["Currency"], "eur"))),
        ("weekday with most events", Rank(N.ENTITY_GROUP, "t0", key=C["Day"], function=N.COUNT, grain=N.GRAIN_WEEKDAY)),
        ("score by weekday", Breakdown(N.SUM, score, "t0", keys=(C["Day"],), grain=N.GRAIN_WEEKDAY)),
        ("hour with most events", Rank(N.ENTITY_GROUP, "t0", key=C["Seen"], function=N.COUNT, grain=N.GRAIN_HOUR)),
        ("score by hour", Breakdown(N.SUM, score, "t0", keys=(C["Seen"],), grain=N.GRAIN_HOUR)),
    ]
    # by the heading a line stands under (2026-12-25), which no column of the sheet holds: the desks' two
    heading, dollars = Col("t1", SECTION), (Equals(D["Currency"], "usd"),)
    cases += [("highest amount under each heading", Breakdown(N.MAX, amount, "t1", keys=(heading,))), ("dollar desks under each heading", Breakdown(N.COUNT, None, "t1", keys=(heading,), where=dollars)),
              ("different currencies under each heading", Breakdown(N.COUNT_DISTINCT, D["Currency"], "t1", keys=(heading,))),
              ("heading with the highest dollar total", Rank(N.ENTITY_GROUP, "t1", N.HIGHEST, dollars, amount, key=heading, function=N.SUM)),
              ("top dollar desk under each heading", Rank(N.ENTITY_LINE, "t1", N.HIGHEST, dollars, amount, (D["Desk"],), each=heading)),
              ("top currency under each heading", Rank(N.ENTITY_GROUP, "t1", N.HIGHEST, (), amount, key=D["Currency"], function=N.SUM, each=heading)),
              ("dollar desks with their heading", Show("t1", (heading, D["Desk"]), dollars, listing=True)),
              # amounts in several currencies are ranked inside each, and all of them so (Rank.apart, 2026-12-29)
              ("top desk of each currency", Rank(N.ENTITY_LINE, "t1", N.HIGHEST, (), amount, (D["Desk"],), each=D["Currency"], apart=True)),
              ("every desk by its amount, in each currency", Rank(N.ENTITY_LINE, "t1", N.HIGHEST, (), amount, (D["Desk"],), each=D["Currency"], apart=True, every=True))]
    from engine.program.language import CompareDays, DaysBetween
    T = {name: Col("t2", _names(catalog, "t2").index(name)) for name in tickets["columns"]}
    apart = DaysBetween(T["Opened"], T["Closed"])
    cases += [("average days from opened to closed", Agg(N.AVG, apart, "t2")),
              ("count where closed more than 5 days after opened", Agg(N.COUNT, None, "t2", (CompareDays(apart, N.GT, 5),))),
              ("list where closed more than 5 days after opened", Show("t2", (T["Ticket"],), (CompareDays(apart, N.GT, 5),), listing=True))]
    # the same in weeks, a line's years from a year it writes to a day, and the days from one line's day to another's (2026-12-25)
    from engine.program.language import YearsBetween
    years, first_day = YearsBetween(C["Year"], DateOf(C["Day"])), lambda whose: Agg(N.MIN, DateOf(C["Day"]), "t0", (Equals(name, whose),))     # noqa: E731
    cases += [("list where closed more than 1 week after opened", Show("t2", (T["Ticket"],), (CompareDays(apart, N.GT, 1, "weeks"),), listing=True)),
              ("ticket open the longest", Rank(N.ENTITY_LINE, "t2", measure=apart, shown=(T["Ticket"],))),
              ("average weeks from opened to closed", Stated(Agg(N.AVG, apart, "t2"), time="weeks")),
              ("average years from year to day", Agg(N.AVG, years, "t0")),
              ("count where day is at least 3 years after year", Agg(N.COUNT, None, "t0", (CompareDays(years, N.GE, 3, "years"),))),
              ("name with the most years from year to day", Rank(N.ENTITY_LINE, "t0", measure=years, shown=(name,))),
              ("average years for each name", Breakdown(N.AVG, years, "t0", (name,))),
              ("days from ann's day to bob's", Calc(first_day("bob"), N.MINUS, first_day("ann"))),
              ("weeks from ann's day to bob's", Stated(Calc(first_day("bob"), N.MINUS, first_day("ann")), time="weeks")),
              ("count in the first half of any year", Agg(N.COUNT, None, "t0", (InPeriod(C["Day"], PeriodSpan("range", month=1, through=6)),))),
              ("list from december through february", Show("t0", (name,), (InPeriod(C["Day"], PeriodSpan("range", month=12, through=2)),), listing=True))]
    # a figure worked out from a line's columns against a number (language.CompareFigure, 2026-12-25)
    from engine.program.language import CompareFigure, FigureBetween
    cases += [("count where score is 1 to 4 above bonus", Agg(N.COUNT, None, "t0", (FigureBetween(CompareFigure(RowArithmetic(score, "-", bonus), N.GE, 1), CompareFigure(RowArithmetic(score, "-", bonus), N.LE, 4)),))),
              ("list where score and bonus are more than 1 and fewer than 5 apart", Show("t0", (name,), (FigureBetween(CompareFigure(Size(RowArithmetic(score, "-", bonus)), N.GT, 1), CompareFigure(Size(RowArithmetic(score, "-", bonus)), N.LT, 5)),), listing=True)),
              ("count where score and bonus are at most 2 apart", Agg(N.COUNT, None, "t0", (CompareFigure(Size(RowArithmetic(score, "-", bonus)), N.LE, 2),))),
              ("list where score is at least 1 above bonus", Show("t0", (name,), (CompareFigure(RowArithmetic(score, "-", bonus), N.GE, 1),), listing=True)),
              ("count where score and bonus together are above 6", Agg(N.COUNT, None, "t0", (CompareFigure(RowArithmetic(score, N.PLUS, bonus), N.GT, 6),))),
              ("total of score where bonus is under half of the two", Agg(N.SUM, score, "t0", (CompareFigure(RowArithmetic(bonus, N.OVER, Across((score, bonus))), N.LT, 0.5),))),
              ("name with score and bonus furthest apart", Rank(N.ENTITY_LINE, "t0", measure=Size(RowArithmetic(score, "-", bonus)), shown=(name,))),
              ("score as a share of the two in 2024", Calc(Agg(N.SUM, score, "t0", (in_2024,)), N.OVER, Agg(N.SUM, Across((score, bonus)), "t0", (in_2024,)))),
              ("average of each line's score as a share of the two", Agg(N.AVG, RowArithmetic(score, N.OVER, Across((score, bonus))), "t0"))]
    from engine.program.language import AverageAcross     # a line's own average over several of its columns (2026-12-27)
    of_two = AverageAcross((score, bonus))
    cases += [("highest average of a line's score and bonus", Agg(N.MAX, of_two, "t0")),
              ("name with the best average of the two", Rank(N.ENTITY_LINE, "t0", measure=of_two, shown=(name,))),
              ("average of the two for each name", Breakdown(N.AVG, of_two, "t0", (name,))),
              ("name with the highest average of the two over its lines", Rank(N.ENTITY_GROUP, "t0", key=name, function=N.AVG, measure=of_two)),
              ("list where the average of the two is above 5", Show("t0", (name,), (CompareFigure(of_two, N.GT, 5),), listing=True)),
              ("count where the average of the two is above everyone's", Agg(N.COUNT, None, "t0", (CompareOwn(of_two, N.GT, N.AVG),))),
              ("count where score is above the average of the two", Agg(N.COUNT, None, "t0", (CompareFigure(RowArithmetic(score, "-", of_two), N.GT, 0),))),
              ("highest score as a multiple of the average of the two", Agg(N.MAX, RowArithmetic(score, N.OVER, of_two), "t0"))]
    from engine.program.language import InPeriod, PeriodSpan
    cases += [("count where opened falls on day 1 of a month", Agg(N.COUNT, None, "t2", (InPeriod(T["Opened"], PeriodSpan("day", monthday=1)),)))]     # a day of any month (2026-12-23)
    # the highest group's figure against the lowest's (language.group_gap, 2026-12-23): each end over the groups' own sheet
    highest, above_3 = Rank(N.ENTITY_GROUP, "t0", key=name, function=N.AVG, measure=score, figure=True), (Compare(score, N.GT, 3),)
    busiest = Rank(N.ENTITY_GROUP, "t0", N.HIGHEST, above_3, key=name, function=N.COUNT, figure=True)
    cases += [("gap between the highest and the lowest average score by name", Calc(highest, N.MINUS, dataclasses.replace(highest, direction=N.LOWEST))),
              ("the busiest name's lines above 3 over the quietest's", Calc(busiest, N.OVER, dataclasses.replace(busiest, direction=N.LOWEST)))]
    # the top group's figure asked, and the group beside it (2026-12-25): the Result's order is not the sheets'
    most = Rank(N.ENTITY_GROUP, "t0", key=name, function=N.SUM, measure=score, figure=True)
    cases += [("the total of the name with the highest total score", most), ("the lines of the quietest name above 3", dataclasses.replace(busiest, direction=N.LOWEST)),
              ("the total of the year with the highest total score", dataclasses.replace(most, key=C["Day"], grain=N.GRAIN_YEAR)),
              ("top scorer, a tie Z to A", Rank(N.ENTITY_LINE, "t0", measure=score, shown=(name,), tie=N.TIE_DOWN)),
              ("name with the highest total score, a tie A to Z", dataclasses.replace(most, figure=False, tie=N.TIE_UP)),
              ("lines per 1,000 of score", Stated(Calc(Agg(N.COUNT, None, "t0"), N.OVER, Agg(N.SUM, score, "t0")), per=1000)),
              ("total score with the summary lines", Agg(N.SUM, score, "t0", summaries=True))]
    # answers worked out whose sheets could not be laid out, so an error stood in their place: a figure told by its size
    # beside a figure of other lines, a count of every line the sheet prints, and a longest run held against other lines (2026-12-29)
    change, above_bob = RowArithmetic(bonus, "-", score), conditions["compare line"]
    cases += [("size of the change of those above bob", Agg(N.SUM, change, "t0", (above_bob,), magnitude=True)),
              ("largest change of those above the average", Rank(N.ENTITY_LINE, "t0", where=(conditions["above its average"],), measure=Size(change), shown=(name,))),
              ("the change after bob by its size", Show("t0", (bonus,), (Equals(name, "bob"),), step=N.AFTER, magnitude=True)),
              ("name with the largest change by size in the latest year", Rank(N.ENTITY_GROUP, "t0", where=(conditions["in its latest year"],), key=name, function=N.SUM, measure=change, by_size=True)),
              ("top scorer by size of those above bob, a tie Z to A", Rank(N.ENTITY_LINE, "t0", where=(above_bob,), measure=Size(score), shown=(name,), tie=N.TIE_DOWN)),
              ("every line of the sheet, its summary lines among them", Agg(N.COUNT, None, "t0", summaries=True)),
              ("longest run in the latest year", Agg(N.LONGEST_RUN, None, "t0", (conditions["in its latest year"],))),
              ("longest run above di", Agg(N.LONGEST_RUN, None, "t0", (CompareLine(score, N.GT, name, "di"),))),
              ("lines after bob that score above di", Agg(N.COUNT, None, "t0", (conditions["line order"], CompareLine(score, N.GT, name, "di")))),
              ("the line after the first one above the average", Show("t0", (name,), (conditions["above its average"],), step=N.AFTER))]
    # the sheet itself (2026-12-24): its own columns listed, then counted; its blank cells listed, then counted by column
    cases += [("number of columns", Agg(N.COLUMN_COUNT, None, "t0")),
              ("column with the most blank cells", Rank(N.ENTITY_PEER, "t0", blanks=True))]
    # what each line comes to from three of its columns or more, and one table's figure against another's (2026-12-25)
    from engine.program.language import LineAmount
    net, profit = LineAmount(N.AMOUNT_LESS, score, bonus, C["Mixed"], percent=True), LineAmount(N.AMOUNT_PROFIT, score, bonus, C["Mixed"], True, C["Year"])
    cases += [("total of bonus times score less its mixed percent", Agg(N.SUM, net, "t0")),
              ("average in 2024 of the mixed percent of bonus times score", Agg(N.AVG, LineAmount(N.AMOUNT_SHARE, score, bonus, C["Mixed"], True), "t0", (in_2024,))),
              ("name with the most of bonus times score with its mixed percent added", Rank(N.ENTITY_GROUP, "t0", key=name, function=N.SUM, measure=LineAmount(N.AMOUNT_PLUS, score, bonus, C["Mixed"], True))),
              ("profit for each name", Breakdown(N.SUM, profit, "t0", (name,))),
              ("top line by profit", Rank(N.ENTITY_LINE, "t0", measure=profit, shown=(name,))),
              ("total score less total amount", Calc(Agg(N.SUM, score, "t0"), N.MINUS, Agg(N.SUM, amount, "t1"))),
              ("events in 2024 over tickets", Calc(Agg(N.COUNT, None, "t0", (in_2024,)), N.OVER, Agg(N.COUNT, None, "t2")))]
    from engine.program.language import InUnit, Quantity
    R = {name: Col("t3", _names(catalog, "t3").index(name)) for name in trips["columns"]}
    minutes, hours = (DaysBetween(R["Start"], R["End"], unit, True) for unit in ("minutes", "hours"))
    ten, spread, twenty = (Quantity(numbers, ("kilometres",) * len(numbers), "miles") for numbers in ((10.0,), (4.0, 20.0), (20.0,)))
    metric = InUnit(R["Miles"], "miles", "kilometres")
    cases += [("average trip in minutes", Agg(N.AVG, minutes, "t3")), ("average trip in weeks", Agg(N.AVG, DaysBetween(R["Start"], R["End"], "weeks"), "t3")),
              ("trips of 10 to 100 minutes", Agg(N.COUNT, None, "t3", (FigureBetween(CompareDays(minutes, N.GE, 10.0), CompareDays(minutes, N.LE, 100.0)),))),
              ("trips that ended less than 100 minutes after they began, and after it at all", Agg(N.COUNT, None, "t3", (FigureBetween(CompareDays(minutes, N.GT, 0.0), CompareDays(minutes, N.LT, 100.0)),))),
              ("trips whose two times are at most 2 hours apart", Agg(N.COUNT, None, "t3", (CompareDays(Size(hours), N.LE, 2.0),))),
              ("which trips have two times at most 2 hours apart", Show("t3", (R["Trip"],), (CompareDays(Size(hours), N.LE, 2.0),), listing=True)),
              ("trips of more than an hour", Agg(N.COUNT, None, "t3", (CompareDays(hours, N.GT, 1.0),))), ("which trips took more than an hour", Show("t3", (R["Trip"],), (CompareDays(hours, N.GT, 1.0),), listing=True)),
              ("longest trip", Rank(N.ENTITY_LINE, "t3", N.HIGHEST, (), minutes, (R["Trip"],))), ("average trip by zone", Breakdown(N.AVG, minutes, "t3", (R["Zone"],))),
              ("slowest zone", Rank(N.ENTITY_GROUP, "t3", N.HIGHEST, (), minutes, key=R["Zone"], function=N.AVG)), ("zones averaging above 30 minutes", Groups("t3", R["Zone"], N.AVG, (), minutes, N.GT, 30.0, True)),
              ("trips over 10 kilometres", Agg(N.COUNT, None, "t3", (Compare(R["Miles"], N.GT, ten.converted[0], stated=ten),))), ("trips of 4 to 20 kilometres", Agg(N.COUNT, None, "t3", (Between(R["Miles"], *spread.converted, stated=spread),))),
              ("average kilometres", Agg(N.AVG, metric, "t3")), ("kilometres by zone", Breakdown(N.SUM, metric, "t3", (R["Zone"],))),
              ("zones averaging over 20 kilometres", Groups("t3", R["Zone"], N.AVG, (), R["Miles"], N.GT, twenty.converted[0], True, stated=twenty)),
              ("whether the average is over 20 kilometres", Check(N.VERSUS, Agg(N.AVG, R["Miles"], "t3"), op=N.GT, number=twenty.converted[0], stated=twenty))]
    # two cells of a line set against each other (2026-12-25)
    kept = {name: CompareColumns(R[a], op, R[b], of=of) for name, a, op, b, of in (
        ("in one zone", "Zone", N.EQ, "End zone", N.CELL_TEXTS), ("to another zone", "Zone", N.NE, "End zone", N.CELL_TEXTS), ("within a day", "Start", N.EQ, "End", N.CELL_DAYS),
        ("over midnight", "Start", N.NE, "End", N.CELL_DAYS), ("ended after they began", "End", N.GT, "Start", N.CELL_MOMENTS))}
    # and a line's day or moment against a named line's (2026-12-26)
    kept |= {name: CompareLine(R["Start"], op, R["Trip"], "b", of=of) for name, op, of in (
        ("starting after b", N.GT, N.CELL_MOMENTS), ("starting on b's day", N.EQ, N.CELL_DAYS), ("starting on b's day or before", N.LE, N.CELL_DAYS))}
    cases += [(f"trips {name}", Agg(N.COUNT, None, "t3", (condition,))) for name, condition in kept.items()]
    cases += [("events before Bob's", Agg(N.COUNT, None, "t0", (CompareLine(C["Day"], N.LT, name, "bob", of=N.CELL_DAYS),))), ("who came after Bob", Show("t0", (name,), (CompareLine(C["Day"], N.GT, name, "bob", of=N.CELL_DAYS),), listing=True))]
    cases += [("which trips stayed in one zone", Show("t3", (R["Trip"],), (kept["in one zone"],), listing=True)), ("average miles of the trips in one zone", Agg(N.AVG, R["Miles"], "t3", (kept["in one zone"],))),
              ("share of the trips in one zone", Calc(Agg(N.COUNT, None, "t3", (kept["in one zone"],)), N.OVER, Agg(N.COUNT, None, "t3")))]
    # a figure worked out from two cells of a line: measured, ranked, grouped, and held against a number (2026-12-25)
    E = {name: Col("t0", _names(catalog, "t0").index(name)) for name in events["columns"]}
    ahead, apart, both = RowArithmetic(E["Score"], N.MINUS, E["Bonus"]), Size(RowArithmetic(E["Score"], N.MINUS, E["Bonus"])), RowArithmetic(E["Score"], N.MINUS, E["Mixed"], both=True)
    cases += [("lines whose score is more than 4 above their bonus", Agg(N.COUNT, None, "t0", (CompareFigure(ahead, N.GT, 4.0),))),
              ("whose score and bonus are at least 5 apart", Show("t0", (E["Name"],), (CompareFigure(apart, N.GE, 5.0),), listing=True)),
              ("average gap between score and bonus", Agg(N.AVG, apart, "t0")), ("average gap of those at least 5 apart", Agg(N.AVG, apart, "t0", (CompareFigure(apart, N.GE, 5.0),))),
              ("whose score is furthest above their bonus", Rank(N.ENTITY_LINE, "t0", N.HIGHEST, (), ahead, (E["Name"],))),
              ("average score less mixed where both are filled", Agg(N.AVG, both, "t0")), ("lines below 0 where both are filled", Agg(N.COUNT, None, "t0", (CompareFigure(both, N.LT, 0.0),)))]
    # groups no column lists (names.GROUP_GRAINS, 2026-12-25): each kind for each form a key has, and groups kept, placed and averaged over a date's own months and years
    from engine.program.names import GROUP_GRAINS
    busiest_week = Rank(N.ENTITY_GROUP, "t0", key=C["Day"], function=N.COUNT, grain="week")
    by = {"quarter": C["Day"], "half_year": C["Day"], "week": C["Day"], "weekend": C["Day"], "years:10": C["Year"], "width:5": score, "ranges:..<4|4..8|8..": score}
    assert {grain.partition(":")[0] for grain in by} == set(GROUP_GRAINS), GROUP_GRAINS
    for grain, column in by.items():
        cases += [(f"count by {grain}", Breakdown(N.COUNT, None, "t0", keys=(column,), grain=grain)), (f"bonus above 1 by {grain}", Breakdown(N.SUM, bonus, "t0", keys=(column,), grain=grain, where=(Compare(bonus, N.GT, 1),))),
                  (f"{grain} with the most bonus", Rank(N.ENTITY_GROUP, "t0", key=column, function=N.SUM, measure=bonus, grain=grain)), (f"number of {grain}", Agg(N.COUNT_DISTINCT, column, "t0", grain=grain))]
    ranged = Rank(N.ENTITY_GROUP, "t0", key=score, function=N.SUM, measure=score, grain="width:5")     # a number over ranges of itself
    cases += [("points of each range of 5 points", Breakdown(N.SUM, score, "t0", keys=(score,), grain="width:5")), ("average points of each range of points", Breakdown(N.AVG, score, "t0", keys=(score,), grain="ranges:..<4|4..8|8..")),
              ("range of 5 points with the most points", ranged), ("points of that range", dataclasses.replace(ranged, figure=True))]
    cases += [("two busiest weeks", dataclasses.replace(busiest_week, count=2)), ("lines of the busiest week", dataclasses.replace(busiest_week, figure=True)),
              ("place of a quarter", Rank(N.ENTITY_GROUP, "t0", key=C["Day"], function=N.SUM, measure=score, grain="quarter", place=Named(C["Day"], "2024-Q1"))),
              ("place of a year", Rank(N.ENTITY_GROUP, "t0", key=C["Day"], function=N.SUM, measure=score, grain=N.GRAIN_YEAR, place=Named(C["Day"], "2024"))),
              ("months with more than one event", Groups("t0", C["Day"], N.COUNT, op=N.GT, number=1, grain=N.GRAIN_MONTH)),
              ("quarters scoring above 5", Groups("t0", C["Day"], N.SUM, measure=score, op=N.GT, number=5, listing=True, grain="quarter")),
              ("years with one event", Groups("t0", C["Day"], N.KEPT_SINGLE, grain=N.GRAIN_YEAR)),
              ("any week with more than one event", Check(N.ANY, Groups("t0", C["Day"], N.COUNT, op=N.GT, number=1, grain="week"))),
              ("gap between the best and the worst quarter", Calc(Rank(N.ENTITY_GROUP, "t0", key=C["Day"], function=N.SUM, measure=score, grain="quarter", figure=True), N.MINUS,
                                                                   Rank(N.ENTITY_GROUP, "t0", N.LOWEST, key=C["Day"], function=N.SUM, measure=score, grain="quarter", figure=True))),
              ("average events per week", Calc(Agg(N.COUNT, None, "t0", (InPeriod(C["Day"], PeriodSpan("range", "2024-01-05", "2025-03-15")),)), N.OVER, Agg(N.COUNT_DISTINCT, C["Day"], "t0", grain="week"))),
              ("average events per range of 5 points", Calc(Agg(N.COUNT, None, "t0", (IsBlank(score, True),)), N.OVER, Agg(N.COUNT_DISTINCT, score, "t0", grain="width:5")))]
    # how many different values of another column each group holds (2026-12-25), and groups ranked, kept and averaged by it
    zone, end, short = R["Zone"], R["End zone"], (Compare(R["Miles"], N.LT, 50),)
    most = Rank(N.ENTITY_GROUP, "t3", N.HIGHEST, short, end, key=zone, function=N.COUNT_DISTINCT)
    cases += [("different end zones of each zone", Breakdown(N.COUNT_DISTINCT, end, "t3", (zone,), short)), ("different names of each month", Breakdown(N.COUNT_DISTINCT, name, "t0", (C["Day"],), grain=N.GRAIN_MONTH)),
              ("different scores of each quarter", Breakdown(N.COUNT_DISTINCT, score, "t0", (C["Day"],), grain="quarter")),
              ("zone with the most different end zones", most), ("zone with the fewest different end zones", dataclasses.replace(most, direction=N.LOWEST)), ("how many end zones that zone has", dataclasses.replace(most, figure=True)),
              ("two zones with the most different end zones", dataclasses.replace(most, count=2)), ("zones of more than one end zone", Groups("t3", zone, N.KEPT_REPEATED, short, end)),
              ("which zones have one end zone", Groups("t3", zone, N.KEPT_SINGLE, short, end, listing=True)), ("zones of at least 2 end zones", Groups("t3", zone, N.COUNT, (), end, N.GE, 2)),
              ("any zone of more than 2 end zones", Check(N.ANY, Groups("t3", zone, N.COUNT, (), end, N.GT, 2))),
              ("average different end zones of a zone", Calc(Agg(N.COUNT_DISTINCT, zone, "t3", also=end), N.OVER, Agg(N.COUNT_DISTINCT, zone, "t3")))]
    # a figure worked out of two for each group (2026-12-25): each kind of calculation, for each group and as the group it is highest or lowest for
    from engine.program.language import GroupCalc
    from engine.program.names import GROUP_CALC
    # pairs of which a key is a part of a date or a range of a number (2026-12-25): broken down by, ranked, counted apart and worked out for
    each = Breakdown(N.SUM, score, "t0", (C["Day"], name), grain="quarter")
    busiest = Rank(N.ENTITY_GROUP, "t3", key=R["Start"], function=N.COUNT, grain=N.GRAIN_WEEKDAY, also=R["Start"], second=N.GRAIN_HOUR)
    cases += [("points by quarter and name", each), ("points by quarter and name above 1", dataclasses.replace(each, where=(Compare(score, N.GT, 1),))), ("events by month and name", Breakdown(N.COUNT, None, "t0", (C["Day"], name), grain=N.GRAIN_MONTH)),
              ("trips by weekday and hour", Breakdown(N.COUNT, None, "t3", (R["Start"], R["Start"]), grain=N.GRAIN_WEEKDAY, second=N.GRAIN_HOUR)),
              ("points by year and range of 5 of the bonus", Breakdown(N.SUM, score, "t0", (C["Day"], bonus), grain=N.GRAIN_YEAR, second="width:5")),
              ("different names by year and mixed", Breakdown(N.COUNT_DISTINCT, name, "t0", (C["Day"], C["Mixed"]), grain=N.GRAIN_YEAR)),
              ("quarter and name with the most points", Rank(N.ENTITY_GROUP, "t0", key=C["Day"], function=N.SUM, measure=score, grain="quarter", also=name)),
              ("busiest weekday and hour", busiest), ("two quietest weekdays and hours", dataclasses.replace(busiest, direction=N.LOWEST, count=2)),
              ("share scoring above 4, by year and name", Breakdown(GROUP_CALC, GroupCalc(Calc(Agg(N.COUNT, None, "t0", (Compare(score, N.GT, 4),)), N.OVER, Agg(N.COUNT, None, "t0"))), "t0", (C["Day"], name), grain=N.GRAIN_YEAR))]
    trip, miles = Agg(N.COUNT, None, "t3"), R["Miles"]
    # a ranking inside every group (2026-12-25): its lines by a figure, a day and their place as listed, one, some, at a
    # place and with its ties broken; its groups by their lines, their miles and a part of the date; and each group's own first and last day
    longest = Rank(N.ENTITY_LINE, "t3", measure=miles, shown=(R["Trip"],), each=zone)
    common = Rank(N.ENTITY_GROUP, "t3", key=end, function=N.COUNT, each=zone)
    cases += [("longest trip of each zone", longest), ("shortest trip of each zone", dataclasses.replace(longest, direction=N.LOWEST)), ("longest trip of each zone above 2 miles", dataclasses.replace(longest, where=(Compare(miles, N.GT, 2.5),))),
              ("two longest trips of each zone", dataclasses.replace(longest, count=2)), ("second longest trip of each zone", dataclasses.replace(longest, nth=2)), ("second most miles of each zone", dataclasses.replace(longest, nth=2, shown=(miles,))),
              ("latest trip of each zone", dataclasses.replace(longest, measure=DateOf(R["Start"]))), ("latest trip of each zone, Z to A", dataclasses.replace(longest, measure=DateOf(R["Start"]), tie=N.TIE_DOWN)),
              ("first trip of each zone as listed", dataclasses.replace(longest, direction=N.LOWEST, measure=LineOrder("t3"))), ("last two trips of each zone as listed", dataclasses.replace(longest, measure=LineOrder("t3"), count=2)),
              ("longest trip of each weekday", dataclasses.replace(longest, each=R["Start"], each_grain=N.GRAIN_WEEKDAY)), ("longest trip of each hour", dataclasses.replace(longest, each=R["Start"], each_grain=N.GRAIN_HOUR)),
              ("longest trip of each week and where it was to", dataclasses.replace(longest, each=R["Start"], each_grain="week", shown=(R["Trip"], end))),
              ("most common end of each zone", common), ("two most common ends of each zone", dataclasses.replace(common, count=2)), ("second most common end of each zone", dataclasses.replace(common, nth=2)),
              ("end of the fewest miles of each zone", dataclasses.replace(common, direction=N.LOWEST, function=N.SUM, measure=miles)), ("busiest hour of each weekday", dataclasses.replace(common, key=R["Start"], grain=N.GRAIN_HOUR, each=R["Start"], each_grain=N.GRAIN_WEEKDAY)),
              ("month of the most points in each year", Rank(N.ENTITY_GROUP, "t0", key=C["Day"], grain=N.GRAIN_MONTH, function=N.SUM, measure=score, each=C["Day"], each_grain=N.GRAIN_YEAR)),
              ("best scorer of each year", Rank(N.ENTITY_LINE, "t0", measure=score, shown=(name,), each=C["Day"], each_grain=N.GRAIN_YEAR)),
              ("last day of each zone", Breakdown(N.MAX, DateOf(R["Start"]), "t3", (zone,))), ("first day of each zone above 2 miles", Breakdown(N.MIN, DateOf(R["Start"]), "t3", (zone,), (Compare(miles, N.GT, 2.5),)))]
    # lines by the moments their cells write (2026-12-25): ranked by them, shown with them, their first and last over the
    # table, a day and a group; the time between a column's ends in each unit; and a line at a place from either end
    start, on_the_fifth = R["Start"], Equals(R["Start"], "2024-01-05")
    began = Rank(N.ENTITY_LINE, "t3", measure=DateOf(start, True), shown=(R["Trip"],))
    ends = lambda unit, timed=True, where=(), **more: Calc(Agg(N.MAX, DateOf(start, timed), "t3", where), N.MINUS, Agg(N.MIN, DateOf(start, timed), "t3", where), unit=unit, **more)     # noqa: E731
    row = Rank(N.ENTITY_LINE, "t3", measure=LineOrder("t3"), shown=(R["Trip"],), nth=2)
    cases += [("last trip to start", began), ("first trip to start", dataclasses.replace(began, direction=N.LOWEST)), ("first trip to start and when", dataclasses.replace(began, direction=N.LOWEST, shown=(R["Trip"], zone))),
              ("last two trips to start", dataclasses.replace(began, count=2)), ("second trip to start", dataclasses.replace(began, direction=N.LOWEST, nth=2)), ("last trip of the 5th", dataclasses.replace(began, where=(on_the_fifth,))),
              ("last trip from the south", dataclasses.replace(began, where=(Equals(zone, "south"),))), ("start of the longest trip", dataclasses.replace(began, measure=miles, shown=(start,), timed=(start,))),
              ("trip and start of the shortest trip", dataclasses.replace(began, direction=N.LOWEST, measure=miles, shown=(R["Trip"], start), timed=(start,))), ("start of the last line", dataclasses.replace(row, nth=1, shown=(start,), timed=(start,))),
              ("when trip a started", Show("t3", (start,), (Equals(R["Trip"], "a"),), timed=(start,))), ("when trip a started and ended", Show("t3", (start, R["End"]), (Equals(R["Trip"], "a"),), timed=(start, R["End"]))),
              ("different starts in the north", Show("t3", (start,), (Equals(zone, "north"),), listing=True, timed=(start,))), ("different zones and starts", Show("t3", (zone, start), listing=True, timed=(start,))),
              ("every trip by its moments", Show("t3", (R["Trip"], start, miles), listing=True, every=True, timed=(start,))),
              ("latest start", Agg(N.MAX, DateOf(start, True), "t3")), ("earliest start in the north", Agg(N.MIN, DateOf(start, True), "t3", (Equals(zone, "north"),))),
              ("latest start of each zone", Breakdown(N.MAX, DateOf(start, True), "t3", (zone,))), ("first start of each day", Breakdown(N.MIN, DateOf(start, True), "t3", (start,))), ("last start of each month", Breakdown(N.MAX, DateOf(start, True), "t3", (start,), grain=N.GRAIN_MONTH)),
              ("last trip of each zone to start", dataclasses.replace(began, each=zone)), ("first trip of each day to start", dataclasses.replace(began, direction=N.LOWEST, each=start)), ("start of the longest trip of each zone", dataclasses.replace(began, measure=miles, shown=(start,), timed=(start,), each=zone)),
              ("whether the first trip was b", Check(N.IS, dataclasses.replace(began, direction=N.LOWEST), op=N.EQ, text="b")), ("whether the last trip was the longest", Check(N.SAME, began, right=dataclasses.replace(began, measure=miles))),
              *((f"{unit} from the first start to the last", ends(unit)) for unit in ("hours", "minutes", "weeks")), ("weeks from the first start to the last, by the day", ends("weeks", False)), ("days from the first start to the last", ends(None, False)),
              ("hours from the first start in the south to the last", ends("hours", where=(Equals(zone, "south"),))), ("hours from the first start to the last, rounded", Stated(ends("hours"), places=1)),
              ("size of the hours from the last start to the first", Calc(ends("hours").right, N.MINUS, ends("hours").left, magnitude=True, unit="hours")),
              ("second to last trip as listed", row), ("third trip as listed", dataclasses.replace(row, direction=N.LOWEST, nth=3)), ("second to last trip in the north as listed", dataclasses.replace(row, where=(Equals(zone, "north"),))),
              ("second to last trip of each zone as listed", dataclasses.replace(row, each=zone)), ("second trip of each zone to start", dataclasses.replace(began, direction=N.LOWEST, nth=2, each=zone))]
    figure = lambda function, *where, measure=miles: Agg(function, measure, "t3", tuple(where))     # noqa: E731
    first, second = (InPeriod(R["Start"], PeriodSpan("day", f"2024-01-{day:02d}", f"2024-01-{day:02d}")) for day in (5, 6))
    long = Compare(miles, N.GT, 9)
    worked = {"share of all trips": GroupCalc(Calc(trip, N.OVER, trip), True), "share of all miles": GroupCalc(Calc(figure(N.SUM), N.OVER, figure(N.SUM)), True),
              "share of its trips over 9 miles": GroupCalc(Calc(dataclasses.replace(trip, where=(long,)), N.OVER, trip)), "share of its miles on trips over 9": GroupCalc(Calc(figure(N.SUM, long), N.OVER, figure(N.SUM))),
              "longest less shortest": GroupCalc(Calc(figure(N.MAX), N.MINUS, figure(N.MIN))), "average less the overall one": GroupCalc(Calc(figure(N.AVG), N.MINUS, figure(N.AVG)), True),
              "miles of the 5th less the 6th": GroupCalc(Calc(figure(N.SUM, first), N.MINUS, figure(N.SUM, second))),
              "trips of the 5th less the 6th": GroupCalc(Calc(dataclasses.replace(trip, where=(first,)), N.MINUS, dataclasses.replace(trip, where=(second,)))),
              "change from the 5th to the 6th": GroupCalc(Calc(Calc(figure(N.SUM, second), N.MINUS, figure(N.SUM, first)), N.OVER, figure(N.SUM, first)))}
    for title, held in worked.items():
        cases += [(f"{title}, by zone", Breakdown(GROUP_CALC, held, "t3", (zone,))), (f"zone of the highest {title}", Rank(N.ENTITY_GROUP, "t3", key=zone, function=GROUP_CALC, measure=held))]
    # one figure over another of several lines, the total of the one over the total of the other (names.RATIO, 2026-12-26)
    margin = RowArithmetic(RowArithmetic(score, N.MINUS, bonus), N.OVER, score)
    points = {"bonus over score": RowArithmetic(bonus, N.OVER, score), "margin of score on bonus": margin, "score and bonus over mixed": RowArithmetic(RowArithmetic(score, N.PLUS, bonus), N.OVER, C["Mixed"])}
    for title, held in points.items():
        ranked = Rank(N.ENTITY_GROUP, "t0", key=name, function=N.RATIO, measure=held)
        cases += [(title, Agg(N.RATIO, held, "t0")), (f"{title}, in 2024", Agg(N.RATIO, held, "t0", (in_2024,))), (f"{title}, by name", Breakdown(N.RATIO, held, "t0", (name,))),
                  (f"{title}, by year", Breakdown(N.RATIO, held, "t0", (C["Day"],), grain=N.GRAIN_YEAR)), (f"{title}, by year and name", Breakdown(N.RATIO, held, "t0", (C["Day"], name), grain=N.GRAIN_YEAR)),
                  (f"{title}, by quarter above 1", Breakdown(N.RATIO, held, "t0", (C["Day"],), (Compare(score, N.GT, 1),), grain="quarter")),
                  (f"lowest {title} of a year", Rank(N.ENTITY_GROUP, "t0", N.LOWEST, key=C["Day"], function=N.RATIO, measure=held, grain=N.GRAIN_YEAR, figure=True)),
                  (f"name of the highest {title}", ranked), (f"two names of the highest {title}", dataclasses.replace(ranked, count=2)), (f"names in the order of {title}", dataclasses.replace(ranked, every=True)),
                  (f"average {title} of a line", Agg(N.AVG, held, "t0")), (f"name of the line with the highest {title}", Rank(N.ENTITY_LINE, "t0", measure=held, shown=(name,))),
                  (f"lines whose {title} is above a half", Agg(N.COUNT, None, "t0", (CompareFigure(held, N.GT, 0.5),)))]
    all_of, of_2024 = Agg(N.RATIO, margin, "t0"), Agg(N.RATIO, margin, "t0", (in_2024,))
    cases += [("whether the margin is above a fifth", Check(N.VERSUS, all_of, op=N.GT, number=0.2)), ("margin of 2024 less the whole one", Calc(of_2024, N.MINUS, all_of)), ("whether 2024 had the higher margin", Check(N.VERSUS, of_2024, op=N.GT, right=all_of))]
    # one name or period of two columns set against itself, and two names one way round against the other (2026-12-25)
    north, to_north = Equals(zone, "north"), Equals(end, "north")
    south, to_south = Equals(zone, "south"), Equals(end, "south")
    started, ended = (InPeriod(R[column], PeriodSpan("day", "2024-01-06", "2024-01-06")) for column in ("Start", "End"))
    for title, function, measure, left, right in (("miles from the north less miles to it", N.SUM, miles, (north,), (to_north,)), ("average miles from the north less those to it", N.AVG, miles, (north,), (to_north,)),
                                                  ("trips from north to south less those back", N.COUNT, None, (north, to_south), (south, to_north)), ("trips started less trips ended on the 6th", N.COUNT, None, (started,), (ended,)),
                                                  ("trips over 2 miles from the north less those to it", N.COUNT, None, (Compare(miles, N.GT, 2), north), (Compare(miles, N.GT, 2), to_north))):
        first, second = Agg(function, measure, "t3", left), Agg(function, measure, "t3", right)
        cases += [(title, Calc(first, N.MINUS, second)), (f"ratio of {title}", Calc(first, N.OVER, second)), (f"size of {title}", Calc(first, N.MINUS, second, magnitude=True)), (f"whether more: {title}", Check(N.VERSUS, first, op=N.GT, right=second))]
    cases += [("the scores of 2024 with the bonuses of days seen in 2024", Calc(Agg(N.SUM, score, "t0", (in_2024,)), N.PLUS, Agg(N.SUM, bonus, "t0", (InPeriod(C["Seen"], PeriodSpan(P_YEAR, "2024-01-01", "2024-12-31")),)))),
              ("trips from the north or to it", Agg(N.COUNT, None, "t3", (Either(north, to_north),)))]
    # a share against a third, which no decimal writes (semantics.exact), 2026-12-25
    share = Calc(Agg(N.COUNT, None, "t3", (north,)), N.OVER, Agg(N.COUNT, None, "t3"))
    cases += [(f"whether the share from the north is {op} {parts} of 3", Check(N.VERSUS, share, op=op, number=parts / 3)) for op in (N.GT, N.GE, N.LT) for parts in (1, 2)]
    # a name, a number and a year no line holds, alone and beside another condition: a count of 0, a check answered no (2026-12-25)
    for title, unheld in (("zed", Equals(name, "zed")), ("a score of 3", Equals(C["Score"], 3.0)), ("the year 2011", Equals(C["Year"], 2011.0))):
        for beside, where in (("", (unheld,)), (" in 2024", (unheld, in_2024))):
            none = Agg(N.COUNT, None, "t0", where)
            cases += [(f"count of {title}{beside}", none), (f"any {title}{beside}", Check(N.ANY, none)), (f"no {title}{beside}", Check(N.NO, none))]
    cases += [("share of its trips over 9 miles, from the south", Breakdown(GROUP_CALC, worked["share of its trips over 9 miles"], "t3", (zone,), (Equals(end, "south"),))),
              ("two zones of the longest less shortest", Rank(N.ENTITY_GROUP, "t3", key=zone, function=GROUP_CALC, measure=worked["longest less shortest"], count=2))]
    # a number's groups the ranges a question states, a list's items counted apart, periods named one by one, and several
    # columns of a line under one limit (2026-12-25)
    from engine.program.language import CompareEach, InPeriods
    bands = "ranges:..<3|3..6|7.."
    P = {name: Col("t4", _names(catalog, "t4").index(name)) for name in staff["columns"]}
    L = {name: Col("t5", _names(catalog, "t5").index(name)) for name in calls["columns"]}
    shares, lengths = "ranges:..<10%|10%..25%|25%<..", "ranges:..<0:05:00|0:05:00..0:15:00|0:15:00<..=..<5|5..15|15<.. minutes"
    winter = InPeriods(C["Day"], (PeriodSpan(P_MONTH, "2024-01-01", "2024-01-31"), PeriodSpan(P_MONTH, "2024-02-01", "2024-02-29")))
    cases += [("events by range of score", Breakdown(N.COUNT, None, "t0", (score,), grain=bands)),
              ("events up to 3, of 4 to 5 and over 5", Breakdown(N.COUNT, None, "t0", (score,), grain="ranges:..3|4..5|5<..")),
              ("events of 1 to 3 and of 7 to 9", Breakdown(N.SUM, bonus, "t0", (score,), grain="ranges:1..3||7..9")),
              ("events of 3, of 4 to 7 and of 8 and more", Breakdown(N.COUNT, None, "t0", (score,), grain="ranges:3..3|4..7|8..")),
              ("events under 4 and events over 6", Breakdown(N.COUNT, None, "t0", (score,), grain="ranges:..<4||6<..")),
              ("average bonus by range of score in 2024", Breakdown(N.AVG, bonus, "t0", (score,), (in_2024,), grain=bands)),
              ("calls by range of discount", Breakdown(N.COUNT, None, "t5", (L["Discount"],), grain=shares)), ("calls by how long they took", Breakdown(N.COUNT, None, "t5", (L["Took"],), grain=lengths)),
              ("average length by range of discount", Breakdown(N.AVG, L["Took"], "t5", (L["Discount"],), grain=shares)), ("Dana's calls by length", Breakdown(N.COUNT, None, "t5", (L["Took"],), (Equals(L["Agent"], "dana"),), grain=lengths)),
              ("range of discount with the longest call", Rank(N.ENTITY_GROUP, "t5", key=L["Discount"], function=N.MAX, measure=L["Took"], grain=shares)),
              ("range of length with the most calls", Rank(N.ENTITY_GROUP, "t5", key=L["Took"], function=N.COUNT, grain=lengths)),
              ("range of score with the most events", Rank(N.ENTITY_GROUP, "t0", key=score, function=N.COUNT, grain=bands)),
              ("two ranges of score with the lowest total bonus", Rank(N.ENTITY_GROUP, "t0", N.LOWEST, key=score, function=N.SUM, measure=bonus, grain=bands, count=2)),
              ("most spoken language", Rank(N.ENTITY_GROUP, "t4", key=P["Languages"], function=N.COUNT, items=True)),
              ("two languages the fewest on the red team speak", Rank(N.ENTITY_GROUP, "t4", N.LOWEST, (Equals(P["Team"], "red"),), key=P["Languages"], function=N.COUNT, items=True, count=2)),
              ("different languages", Agg(N.COUNT_DISTINCT, P["Languages"], "t4", items=True)),
              ("count in january or february 2024", Agg(N.COUNT, None, "t0", (winter,))),
              ("list in january or february 2024", Show("t0", (name,), (winter,), listing=True))]
    for title, (low, high) in {"each of the two above 1": (2, 2), "either of the two above 1": (1, 2), "exactly one of the two above 1": (1, 1), "neither of the two above 1": (0, 0)}.items():
        cases.append((f"list with {title}", Show("t0", (name,), (CompareEach((score, bonus), N.GT, 1, low, high),), listing=True)))
    for title, (columns, bound, low, high, said) in {"at most one of the two above 1": ((score, bonus), 1, 0, 1, N.LIMIT_MOST), "fewer than two of the two above 1": ((score, bonus), 1, 0, 1, N.LIMIT_FEWER),
                                                     "more than one of the three above 5": ((C["Year"], score, bonus), 5, 2, 3, N.LIMIT_MORE), "more than half of the three above 5": ((C["Year"], score, bonus), 5, 2, 3, N.LIMIT_HALF)}.items():
        limit = CompareEach(columns, N.GT, bound, low, high, said)
        cases += [(f"list with {title}", Show("t0", (name,), (limit,), listing=True)), (f"count with {title}", Agg(N.COUNT, None, "t0", (limit,)))]
    # several figures side by side, of all the lines and of each group, a figure of each of several columns, a row each,
    # and both ends of one ranking (2026-12-26)
    marks = Across((score, bonus))
    opened, clicked = (index_of(catalog.table("t6")).quotients[position] for position in (4, 6))
    to, mailed = Col("t6", 1), Col("t6", 2)
    cases += [("the open rate of all the sends", Agg(N.RATIO, opened, "t6")), ("the open rate of the leads", Agg(N.RATIO, opened, "t6", (Equals(to, "leads"),))),
              ("whether the open rate is above a fifth", Check(N.VERSUS, Agg(N.RATIO, opened, "t6"), op=N.GT, number=0.2)), ("open rate by list", Breakdown(N.RATIO, opened, "t6", (to,))),
              ("the list with the best click rate", Rank(N.ENTITY_GROUP, "t6", N.HIGHEST, (), clicked, key=to, function=N.RATIO)),
              ("open rate and click rate by list", Breakdown(N.RATIO, opened, "t6", (to,), also=((N.RATIO, clicked),))), ("sends, how many went out and the open rate, by list", Breakdown(N.COUNT, None, "t6", (to,), also=((N.SUM, mailed), (N.RATIO, opened)))),
              ("how many went to the leads and their open rate", Breakdown(N.SUM, mailed, "t6", (), (Equals(to, "leads"),), also=((N.RATIO, opened),)))]
    cases += [("how many events and their total score", Breakdown(N.COUNT, None, "t0", also=((N.SUM, score),))),
              ("the lowest and the highest score in 2024", Breakdown(N.MIN, score, "t0", where=(in_2024,), also=((N.MAX, score),))),
              ("the first and the last day", Breakdown(N.MIN, DateOf(C["Day"]), "t0", also=((N.MAX, DateOf(C["Day"])),))),
              ("events and different names of each year", Breakdown(N.COUNT, None, "t0", (C["Day"],), grain=N.GRAIN_YEAR, also=((N.COUNT_DISTINCT, name),))),
              ("total score and average bonus of each quarter", Breakdown(N.SUM, score, "t0", (C["Day"],), grain="quarter", also=((N.AVG, bonus),))),
              ("events and total bonus of each range of score", Breakdown(N.COUNT, None, "t0", (score,), grain=bands, also=((N.SUM, bonus),))),
              ("median and spread of the score for each name", Breakdown(N.MEDIAN, score, "t0", (name,), also=((N.DEVIATION, score),))),
              ("total of each desk in its currency and how many", Breakdown(N.SUM, amount, "t1", (D["Desk"],), unit=D["Currency"], also=((N.COUNT, None),))),
              ("average of the score and of the bonus", Breakdown(N.AVG, marks, "t0", by_column=True)),
              ("lowest and highest of the score and of the bonus in 2024", Breakdown(N.MIN, marks, "t0", where=(in_2024,), by_column=True, also=((N.MAX, marks),))),
              ("how many are above 5 in the score and in the bonus", Breakdown(N.COUNT, marks, "t0", by_column=True, bounds=(N.GT, 5.0))),
              ("the highest and the lowest score", Rank(N.ENTITY_LINE, "t0", N.HIGHEST, (), score, (name,), ends=True)),
              ("the names with the most and the fewest points", Rank(N.ENTITY_GROUP, "t0", N.HIGHEST, (), score, key=name, function=N.SUM, ends=True)),
              ("the years with the most and the fewest events", Rank(N.ENTITY_GROUP, "t0", key=C["Day"], function=N.COUNT, grain=N.GRAIN_YEAR, ends=True)),
              ("the zones with the longest and the shortest gap", Rank(N.ENTITY_GROUP, "t3", key=zone, function=GROUP_CALC, measure=worked["longest less shortest"], ends=True))]
    # several figures side by side, of each group, of each of several columns and of all the lines; both ends of a ranking;
    # ranges stated in thousands over figures in full; either of two ranges, and what lies outside one; two days of a
    # line held against each other, and a line's own against a named line's (2026-12-26)
    both, day, pay, in_thousands = Across((score, bonus)), DateOf(C["Day"]), P["Pay"], {"grain": "ranges:..<30|30..50|50<..=..<30000|30000..50000|50000<.."}
    cases += [("lines, total and average pay for each team", Breakdown(N.COUNT, None, "t4", (P["Team"],), also=((N.SUM, pay), (N.AVG, pay)))),
              ("lowest and highest score", Breakdown(N.MIN, score, "t0", also=((N.MAX, score),))),
              ("lines and highest score in 2024", Breakdown(N.COUNT, None, "t0", (), (in_2024,), also=((N.MAX, score),))),
              ("first and last day", Breakdown(N.MIN, day, "t0", also=((N.MAX, day),))),
              ("total score and average bonus by year", Breakdown(N.SUM, score, "t0", (C["Day"],), grain=N.GRAIN_YEAR, also=((N.AVG, bonus),))),
              ("lines and total amount by currency", Breakdown(N.COUNT, None, "t1", unit=D["Currency"], also=((N.SUM, amount),))),
              ("average of each of score and bonus", Breakdown(N.AVG, both, "t0", by_column=True)),
              ("lowest and highest of each of score and bonus in 2024", Breakdown(N.MIN, both, "t0", (), (in_2024,), also=((N.MAX, both),), by_column=True)),
              ("lines below 5 in each of score and bonus", Breakdown(N.COUNT, both, "t0", by_column=True, bounds=(N.LT, 5))),
              ("lines of at least 6 in each of score and bonus in 2024", Breakdown(N.COUNT, both, "t0", (), (in_2024,), by_column=True, bounds=(N.GE, 6))),
              ("staff by range of pay in thousands", Breakdown(N.COUNT, None, "t4", (pay,), **in_thousands)),
              ("average pay by range of pay in thousands", Breakdown(N.AVG, pay, "t4", (pay,), **in_thousands)),
              ("range of pay in thousands with the most staff", Rank(N.ENTITY_GROUP, "t4", key=pay, function=N.COUNT, **in_thousands)),
              ("highest and lowest score", Rank(N.ENTITY_LINE, "t0", measure=score, shown=(name,), ends=True)),
              ("highest and lowest bonus in 2024", Rank(N.ENTITY_LINE, "t0", where=(in_2024,), measure=bonus, shown=(name, C["Day"]), ends=True)),
              ("names of the last and the first day", Rank(N.ENTITY_LINE, "t0", measure=day, shown=(name,), ends=True)),
              ("names with the highest and the lowest total score", Rank(N.ENTITY_GROUP, "t0", key=name, function=N.SUM, measure=score, ends=True)),
              ("currencies with the most and the fewest lines", Rank(N.ENTITY_GROUP, "t1", key=D["Currency"], function=N.COUNT, ends=True)),
              ("years with the highest and the lowest average bonus", Rank(N.ENTITY_GROUP, "t0", key=C["Day"], function=N.AVG, measure=bonus, grain=N.GRAIN_YEAR, ends=True)),
              ("which of score and bonus is highest and which lowest", Rank(N.ENTITY_PEER, "t0", peers=(score.position, bonus.position), ends=True)),
              ("which of score and bonus is highest and which lowest for bob", Rank(N.ENTITY_PEER, "t0", where=(Equals(name, "bob"),), peers=(score.position, bonus.position), ends=True))]
    ways = {"in either of two ranges": Either(Between(score, 2, 4), Between(score, 7, 9)), "in a range or above a number": Either(Between(score, 2, 4), Compare(score, N.GT, 6)),
            "below a number or in a range": Either(Compare(score, N.LT, 3), Between(score, 6, 7)), "seen before bob": CompareLine(C["Seen"], N.LT, name, "bob", of=N.CELL_MOMENTS),
            "seen after its day": CompareColumns(C["Seen"], N.GT, C["Day"], of=N.CELL_DAYS), "seen on its day": CompareColumns(C["Seen"], N.EQ, C["Day"], of=N.CELL_DAYS)}
    for said, op in (("after", N.GT), ("on or after", N.GE), ("before", N.LT), ("on or before", N.LE), ("on", N.EQ), ("on another day than", N.NE)):
        ways[f"{said} bob's day"] = CompareLine(C["Day"], op, name, "bob", of=N.CELL_DAYS)
        ways[f"closed {said} the day it opened"] = CompareColumns(T["Closed"], op, T["Opened"], of=N.CELL_DAYS)
    for title, condition in ways.items():
        table, shown = ("t2", T["Ticket"]) if title.startswith("closed") else ("t0", name)
        cases += [(f"count where {title}", Agg(N.COUNT, None, table, (condition,))), (f"list where {title}", Show(table, (shown,), (condition,), listing=True))]
    # one total over another, of all the lines, of each group and as a ranking; the different values of a column counted
    # for each group, beside other figures and as a ranking; a share of a column, a figure worked out in steps and one of
    # two units in full against a number; and which of two totals in two units is the larger, by its name (2026-12-26)
    over, by_year, languages = RowArithmetic(score, N.OVER, bonus), {"grain": N.GRAIN_YEAR}, P["Languages"]
    total = lambda column, *where: Agg(N.SUM, column, "t0", where)     # noqa: E731
    larger = lambda powers, said, *where: Check(N.VERSUS, Calc(total(score, *where), N.MINUS, total(bonus, *where), powers=powers), None, 0.0, said=said)     # noqa: E731
    cases += [("score over bonus", Agg(N.RATIO, over, "t0")), ("score over bonus in 2024", Agg(N.RATIO, over, "t0", (in_2024,))),
              ("score over bonus for each name", Breakdown(N.RATIO, over, "t0", (name,))), ("score over bonus by year", Breakdown(N.RATIO, over, "t0", (C["Day"],), **by_year)),
              ("name with the highest score over bonus", Rank(N.ENTITY_GROUP, "t0", key=name, function=N.RATIO, measure=over)),
              ("year with the lowest score over bonus", Rank(N.ENTITY_GROUP, "t0", N.LOWEST, key=C["Day"], function=N.RATIO, measure=over, **by_year)),
              ("different names by year", Breakdown(N.COUNT_DISTINCT, name, "t0", (C["Day"],), **by_year)),
              ("staff, different languages and lowest pay for each team", Breakdown(N.COUNT, None, "t4", (P["Team"],), also=((N.COUNT_DISTINCT, languages), (N.MIN, pay)))),
              ("staff, different teams and highest pay", Breakdown(N.COUNT, None, "t4", also=((N.COUNT_DISTINCT, P["Team"]), (N.MAX, pay)))),
              ("teams with the most different languages", Rank(N.ENTITY_GROUP, "t4", key=P["Team"], function=N.COUNT_DISTINCT, measure=languages)),
              ("year with the highest lowest bonus", Rank(N.ENTITY_GROUP, "t0", key=C["Day"], function=N.MIN, measure=bonus, **by_year)),
              ("team with the lowest highest pay", Rank(N.ENTITY_GROUP, "t4", N.LOWEST, key=P["Team"], function=N.MAX, measure=pay)),
              ("larger of score in millions and bonus in thousands", larger((6, 3), ("Score", "Bonus"))),
              ("smaller of score in thousands and bonus in millions in 2024", larger((3, 6), ("Bonus", "Score"), in_2024)),
              ("score in millions is above bonus in thousands", Check(N.VERSUS, Calc(total(score), N.MINUS, total(bonus), powers=(6, 3)), N.GT, 0.0))]
    less = RowArithmetic(score, N.MINUS, bonus)
    for title, condition in {"bonus percent of score is above 0.1": CompareFigure(PercentOf(score, bonus), N.GT, 0.1), "score less bonus is over half of score": CompareFigure(RowArithmetic(less, N.OVER, score), N.GT, 0.5),
                             "score in thousands less bonus is below 5000": CompareFigure(dataclasses.replace(less, powers=(3, 0)), N.LT, 5000), "score in thousands is above bonus in millions": CompareFigure(dataclasses.replace(less, powers=(3, 6)), N.GT, 0.0)}.items():
        cases += [(f"count where {title}", Agg(N.COUNT, None, "t0", (condition,))), (f"list where {title}", Show("t0", (name,), (condition,), listing=True))]
    # the few months, years, weekdays and hours at the top, a yes or no between two tables' figures and between the two ends
    # of a stretch, what a line comes to against a number, a share by a rate whose cells write a percent, a list in the order
    # of its moments, and whose first or last day it is (2026-12-26). Two tables' figures of one name, "are there more events
    # than tickets", and the months of any year stand under heads the contract refuses, and are no case here yet
    from engine.program.language import period_from_name, rest_of
    few = lambda key, grain, **more: Rank(N.ENTITY_GROUP, "t0", more.pop("direction", N.HIGHEST), key=key, grain=grain, count=2, **{"function": N.COUNT, **more})     # noqa: E731
    within = lambda text: (InPeriod(C["Day"], period_from_name(text)),)     # noqa: E731
    against = lambda left, op, right: Check(N.VERSUS, left, op, right=right)     # noqa: E731
    cases += [("two months with the most events", few(C["Day"], N.GRAIN_MONTH)), ("two years with the highest total score", few(C["Day"], N.GRAIN_YEAR, function=N.SUM, measure=score)),
              ("two weekdays with the lowest average bonus", few(C["Day"], N.GRAIN_WEEKDAY, direction=N.LOWEST, function=N.AVG, measure=bonus)), ("two hours with the most events", few(C["Seen"], N.GRAIN_HOUR)),
              ("score in all is above amount in all", against(total(score), N.GT, Agg(N.SUM, amount, "t1"))),
              ("average score in 2024 is below the average amount in usd", against(Agg(N.AVG, score, "t0", (in_2024,)), N.LT, Agg(N.AVG, amount, "t1", (Equals(D["Currency"], "usd"),)))),
              ("as many events in 2024 as tickets closed by february", against(Agg(N.COUNT, None, "t0", (in_2024,)), N.EQ, Agg(N.COUNT, None, "t2", (InPeriod(T["Closed"], PeriodSpan("range", "2024-01-01", "2024-02-29")),)))),
              ("more events in february 2024 than in march 2025", against(Agg(N.COUNT, None, "t0", within("2024-02")), N.GT, Agg(N.COUNT, None, "t0", within("2025-03")))),
              ("more score on the first day than on the last", against(total(score, *within("2024-01-05")), N.GT, total(score, *within("2025-03-15")))),
              ("count where bonus times score less its mixed percent is above 12", Agg(N.COUNT, None, "t0", (CompareFigure(net, N.GT, 12.0),))),
              ("list where bonus times score less its mixed percent is at most 12", Show("t0", (name,), (CompareFigure(net, N.LE, 12.0),), listing=True)),
              ("total of score times bonus, a rate written as a percent", Agg(N.SUM, PercentOf(score, bonus, whole=1), "t0")),
              ("every line by the moment seen, the latest first", Show("t0", tuple(C.values()), listing=True, every=True, order=N.HIGHEST, by=C["Seen"])),
              ("the moments seen, the latest first", Show("t0", (C["Seen"],), listing=True, timed=(C["Seen"],), order=N.HIGHEST))]
    for quantifier, end, said, period in ((N.ANY, N.OWN_FIRST, "first", "2025-03"), (N.NO, N.OWN_LAST, "last", "2024-02")):
        days = within(period)
        whose = Absent(name, name, (InPeriod(C["Day"], rest_of(index_of(catalog.table("t0")).period_held(days[0]), end)),))
        cases.append((f"{quantifier} line whose name's {said} day falls in {period}", Check(quantifier, Agg(N.COUNT, None, "t0", days, absent=whose))))
    # the figures of a list or one figure told in the size a question names for its answer, over the unit its sheet writes
    # them in: one over 10 to the ``power`` of what is written in 10 to the ``written`` (2026-12-28)
    plain = dict(cases)
    cases += [(f"{title}, in 10^{power}" + (f" of 10^{written}" if written else ""), dataclasses.replace(plain[title], power=power, written=written)) for title, power, written in (
        ("total by name", 3, 0), ("total by desk and currency", 7, 5), ("total score and average bonus of each quarter", 2, 0), ("how many events and their total score", 3, 3), ("average of the score and of the bonus", 2, 0),
        ("open rate by list", 3, 0), ("score by hour", 6, 3), ("line with the highest ratio of two units", 2, 0), ("every line of 2024 by bonus, the lowest first", 3, 0), ("every month by its events", 2, 0),
        ("second highest of the scores", 3, 0), ("group with most score", 3, 0), ("peer with most", 2, 0), ("top scorer, a tie Z to A", 3, 0), ("best scorer of each year", 3, 0), ("highest and lowest score", 2, 0),
        ("top by size", 3, 0), ("the names with the most and the fewest points", 6, 5), ("name with the fewest lines in 2024 of those on at least 1", 2, 0))]
    by = lambda who: Show("t0", (score,), (Equals(name, who),))     # noqa: E731
    cases += [("total in thousands", Stated(Agg(N.SUM, score, "t0"), power=3)), ("total of lakhs in crore, rounded", Stated(Agg(N.SUM, score, "t0"), power=7, unit=5, places=2)),
              ("how far apart two scores are, in hundreds", Stated(Calc(by("bob"), N.MINUS, by("cy"), magnitude=True), power=2)),
              ("how far apart two scores are, rounded", Stated(Calc(by("bob"), N.MINUS, by("cy"), magnitude=True), places=0)),
              ("count where in its latest year, in hundreds", Stated(Agg(N.COUNT, None, "t0", (conditions["in its latest year"],)), power=2)),
              ("top line by profit, a tie Z to A", dataclasses.replace(plain["top line by profit"], tie=N.TIE_DOWN))]
    # an answer that is a day, said as the part of it the question asks for ("what year was it released", 2026-12-28)
    day, opened = C["Day"], T["Opened"]
    cases += [(f"bob's day as its {part}", Show("t0", (day,), (Equals(name, "bob"),), parts=(part,))) for part in N.DAY_SAID]
    cases += [("the different years of the days", Show("t0", (day,), listing=True, parts=(N.GRAIN_YEAR,))), ("the different months of 2024's days, the latest first", Show("t0", (day,), (in_2024,), listing=True, order=N.HIGHEST, parts=(N.GRAIN_CALENDAR_MONTH,))),
              ("each name with the weekday of its day", Show("t0", (name, day), listing=True, parts=(None, N.GRAIN_WEEKDAY))),
              ("the quarter of the best score's day", Rank(N.ENTITY_LINE, "t0", N.HIGHEST, (), score, shown=(day,), parts=(N.GRAIN_QUARTER,))),
              ("name and week of the second best score's day", Rank(N.ENTITY_LINE, "t0", N.HIGHEST, (), score, shown=(name, day), nth=2, parts=(None, N.GRAIN_WEEK))),
              ("the months of the two best scores' days", Rank(N.ENTITY_LINE, "t0", N.HIGHEST, (), score, shown=(name, day), count=2, parts=(None, N.GRAIN_MONTH))),
              ("the years of the best and the worst score's days", Rank(N.ENTITY_LINE, "t0", N.HIGHEST, (), score, shown=(day,), ends=True, parts=(N.GRAIN_YEAR,))),
              ("the year each ticket was first opened", Rank(N.ENTITY_LINE, "t2", N.LOWEST, (), DateOf(opened), shown=(opened,), each=T["Ticket"], parts=(N.GRAIN_YEAR,))),
              ("the year of the first day", Rank(N.ENTITY_LINE, "t0", N.LOWEST, (), DateOf(day), shown=(day,), parts=(N.GRAIN_YEAR,))),
              ("the weekday of 2024's last day", Rank(N.ENTITY_LINE, "t0", N.HIGHEST, (in_2024,), DateOf(day), shown=(day,), parts=(N.GRAIN_WEEKDAY,))),
              ("the month of the second day", Rank(N.ENTITY_LINE, "t0", N.LOWEST, (), DateOf(day), shown=(day,), nth=2, parts=(N.GRAIN_MONTH,))),
              ("the month of any year with the most events", Rank(N.ENTITY_GROUP, "t0", N.HIGHEST, key=day, function=N.COUNT, grain=N.GRAIN_CALENDAR_MONTH)),
              ("months of any year scoring above 6 on average", Groups("t0", day, N.AVG, (), score, N.GT, 6, listing=True, grain=N.GRAIN_CALENDAR_MONTH)),
              ("every month of any year by its average score", Rank(N.ENTITY_GROUP, "t0", N.LOWEST, (), score, key=day, function=N.AVG, grain=N.GRAIN_CALENDAR_MONTH, every=True)),
              ("the first month of each year", Rank(N.ENTITY_LINE, "t0", N.LOWEST, (), DateOf(day), shown=(day,), each=day, each_grain=N.GRAIN_YEAR, parts=(N.GRAIN_CALENDAR_MONTH,)))]
    return catalog, [events, desks, tickets, trips, staff, calls, sends], cases


def _parts(node) -> list:
    """Every form of engine/program/language.py a program holds, at any depth, itself the first."""
    held = [node] if dataclasses.is_dataclass(node) else []
    for value in (getattr(node, field.name) for field in dataclasses.fields(node)) if dataclasses.is_dataclass(node) else \
            node if isinstance(node, (tuple, list)) else ():
        held += _parts(value)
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
    name on every sheet, and a count of groups is headed apart from each group's count of lines. Each form is held as
    served too, its Result the answer's own columns and words (2026-12-25: the contract refused every yes and no, whose
    Result is a word over a sheet's 1 or 0, and a count of the sheet's columns, on trails that were right). It fails when
    a form of engine/program/language.py has no case, or a kind of one: a way groups are kept, a place a text sits in its
    cell, an amount below zero, a line's amount, and each switch of a program that stands alone. The groups kept against
    the overall average had none, and read "where [AVERAGE(Score)] > [AVERAGE(Score)]" over two columns of one name;
    those kept by a share of the whole read so too, and the top group's figure asked stood under the group's name. A
    list's items counted as groups, and ranges the question states, had none until the same day: the sheet they were
    counted on showed the store's own side table (`_t0_items`, `_t0_bands`, "where position = 1"), on the live engine too;
    each line's range now stands beside its number, and each item on a line of its own. The forms of 2026-12-25 and 26
    (several figures side by side, both ends of a ranking, ranges in the unit the question states them in, either of two
    ranges, two days held against each other) had none until 2026-12-26, and the contract read 99 of the 226 labels the
    sheets then stood under: it reads each now. So had one total over another, a ranking by the different values counted
    and a condition on a share or on two units in full, and the contract refused a ratio for each group in the sheet's own
    order; a figure that a form works out with no case fails it too. So had the few months, years, weekdays or hours at the
    top, a figure of one table held against another's, what a line comes to against a number and a first or a last day asked
    about by yes or no, which read right from the start. The figures told in a size (2026-12-28) found three more, one of
    them alone: the different scores in thousands stood under no record of what they are; a rounded count of the latest
    year's lines read "anchor 1 calculated"; and the top line by a worked-out figure, ties Z to A, showed Name twice, blank
    the second time."""
    import typing

    from engine.program import language
    from engine.program import names as N
    from engine.program.execute import run
    from engine.program.lowering import owed
    from engine.program.output import cells_used, formula
    from tests.test_datasets import CHECKED

    catalog, uploads, cases = _census()
    forms = {form for alias in (language.Measure, language.Condition, language.Program) for form in typing.get_args(alias)} | {language.Absent, language.Taken, language.GroupCalc}
    parts = [part for _title, program in cases for part in _parts(program)]
    covered = {type(part) for part in parts}
    assert forms <= covered, f"forms with no census case: {sorted(form.__name__ for form in forms - covered)}"
    kinds = {"kept": set(N.KEPT), "anchor": {N.ANYWHERE, N.STARTS, N.OPENS, N.ENDS, *N.WORDS_AT}, "below": {"", N.SIZE_BELOW, N.FIGURE_BELOW}, "amount": set(N.LINE_AMOUNTS)}
    missing = {field: ways - {getattr(part, field) for part in parts if isinstance(getattr(part, field, None), str)} for field, ways in kinds.items()}
    assert not any(missing.values()), f"kinds of a form with no census case: {missing}"
    switches = {(form, field.name): field.default for form in typing.get_args(language.Program) for field in dataclasses.fields(form) if field.default is not dataclasses.MISSING}
    unset = {f"{form.__name__}.{name}" for (form, name), off in switches.items() if not any(type(program) is form and getattr(program, name) != off for _title, program in cases)}
    assert not unset, f"switches of a program no census case sets: {sorted(unset)}"
    beside = {("beside others", function) for part in parts if type(part) is language.Breakdown for function, _measure in part.also}
    worked = {(type(part).__name__, part.function) for part in parts if type(part) in (language.Agg, language.Breakdown) or type(part) is language.Rank and part.entity == N.ENTITY_GROUP} | beside
    unworked = {(form, function) for form in ("Agg", "Breakdown", "Rank", "beside others") for function in (*N.AGGREGATES, N.RATIO)} - {("beside others", N.COUNT), ("beside others", N.RATIO)} - worked
    assert not unworked, f"figures of a form with no census case: {sorted(unworked)}"
    records, shown = {}, {}
    failures = []
    CHECKED.clear()
    for title, program in cases:
        result, tables = _trail_run(catalog, program)
        record = result.record()
        views = record["views"]
        # its cells and its formula too, for every form (one with no plain formula states "=NA()")
        written = formula(program, tables)
        failures += [f"{title}: {written!r} is no formula"] if not written.startswith("=") else []
        cells_used(program, tables, run(program, tables).rows)
        served = {"views": views, "deterministic": {"owed": owed(program, catalog), "kept_whole": record["kept_whole"]}}
        records[title] = (views, served)
        failures += [f"{title}: {line}" for line in _census_breaks(views, served, uploads)]
        # and with the Result as served: until 2026-12-25 no form was read so, and "the highest average Score of any
        # Name" headed its averages "Name" on the sheet that groups them, in production too
        response = _response(catalog, program, _served_record(catalog, program, (result, tables)))
        shown[title] = response["views"][-1]
        failures += [f"{title}, served: {line}" for line in _census_breaks(response["views"], response, uploads)]
    assert not failures, failures
    unread = {key for key in CHECKED if key.startswith("not made: a ") and any(what in key for what in ("label it cannot read", "formula it cannot read", "it cannot name", "neither sheet shows", "not shown"))}
    assert not unread, f"the contract read no words of some sheet: {unread}"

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
    # a group's own figure beside the same figure over all the lines: headed by what its groups are of
    for title, figure, factor in (("names with more than a fifth of the total score", "SUM(Score)", "(0.2 * [SUM(Score)])"), ("names above the overall average", "AVERAGE(Score)", "[AVERAGE(Score)]")):
        beside, kept = sheet(title, "cross"), sheet(title, "filter")
        assert heads(beside) == ["Name", f"{figure} for each Name", figure] and beside["label"] == f"beside {figure}", (heads(beside), beside["label"])
        assert kept["label"] == f"where [{figure} for each Name] > {factor}" and [row[0] for row in kept["rows"]] == ["Ann", "Bo", "Cy"], kept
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
    # the time between two moments of a line: worked out in its unit on a sheet, blank for the trip with no end, then its
    # figure, its groups or the lines it keeps; a figure in another unit is the column times what one of it is worth
    trip = records["average trip in minutes"][0]
    assert [(view["op"], view["label"]) for view in trip] == [("convert", "calculated"), ("group_agg", "average")] and heads(trip[0])[-1] == "minutes from Start to End", trip
    assert [row[-1] for row in trip[0]["rows"]] == [30.5, 90, 12, 2940, None] and heads(trip[1]) == ["AVERAGE(minutes from Start to End)"] and trip[1]["rows"] == [[768.125]], trip
    assert sheet("trips of more than an hour", "filter")["label"] == "where hours from Start to End > 1" and sheet("trips of more than an hour", "filter")["lines"] == 2, "b and d"
    assert sheet("longest trip", "topn")["rows"] == [["d", 2940]] and sheet("average trip by zone", "sort")["rows"] == [["north", 21.25], ["south", 1515]] and sheet("slowest zone", "topn")["rows"] == [["south", 1515]]
    assert sheet("zones averaging above 30 minutes", "filter", 1)["label"] == "where [AVERAGE(minutes from Start to End)] > 30"
    assert heads(sheet("average kilometres", "convert"))[-1] == "Miles * 1.609344" and records["average kilometres"][0][-1]["rows"] == [["39.428928"]], records["average kilometres"][0][-1]
    assert sheet("trips over 10 kilometres", "filter")["lines"] == 3 and sheet("trips of 4 to 20 kilometres", "filter")["lines"] == 4
    # two cells of a line set against each other: the lines they keep on a sheet, headed by the comparison
    zones = {name: sheet(f"trips {name}", "filter") for name in ("in one zone", "to another zone", "within a day", "over midnight", "ended after they began")}
    assert {name: view["lines"] for name, view in zones.items()} == {"in one zone": 2, "to another zone": 2, "within a day": 2, "over midnight": 2, "ended after they began": 4}, {name: view["lines"] for name, view in zones.items()}
    assert records["average miles of the trips in one zone"][0][-1]["rows"] == [[51.25]], ("a's 2.5 and d's 100", records["average miles of the trips in one zone"][0][-1]["rows"])
    # a figure worked out from two cells of a line: a column of its own on a sheet, the lines a number keeps by it, and
    # the test that a line holds it written once
    ahead = sheet("lines whose score is more than 4 above their bonus", "filter")
    assert ahead["label"] == "where (Score is a number or Bonus is a number) and (Score - Bonus) > 4" and ahead["lines"] == 2, "Ann's 5 and Cy's 8"
    assert sheet("average gap between score and bonus", "convert")["columns"][-1] and heads(sheet("average gap between score and bonus", "convert"))[-1] == "abs((Score - Bonus))"
    assert [row[-1] for row in sheet("average gap between score and bonus", "convert")["rows"]] == [5, 1, 8, 6, 0] and records["average gap between score and bonus"][0][-1]["rows"] == [[4]]
    assert sheet("average gap of those at least 5 apart", "filter")["label"] == "where (Score is a number or Bonus is a number) and abs((Score - Bonus)) >= 5", sheet("average gap of those at least 5 apart", "filter")["label"]
    assert sheet("whose score is furthest above their bonus", "topn")["rows"] == [["Cy", 8]] and sheet("whose score and bonus are at least 5 apart", "sort")["rows"] == [["Ann"], ["Cy"], ["Di"]]
    assert sheet("average score less mixed where both are filled", "filter")["label"] == "where Score is a number and Mixed is a number" and records["average score less mixed where both are filled"][0][-1]["rows"] == [[-16.5]], "Ann's -5 and Di's -28"
    assert sheet("lines below 0 where both are filled", "filter")["label"] == "where Score is a number and Mixed is a number and (Score - Mixed) < 0"
    views, served = records["average trip in minutes"]
    views[-1]["rows"] = [[614.5]]
    assert _census_breaks(views, served, uploads), "614.5 minutes, the five trips' share, passed for the 768.125 the four that ended average"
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
    months = sheet("the month of any year with the most events", "group_agg")
    assert heads(months) == ["calendar month of Day", "number of lines"] and months["rows"] == [["January", 1], ["February", 2], ["March", 2]], "a month by its name on every sheet, as the Result says it, in the year's order"
    assert sheet("score by weekday", "sort")["rows"] == [["Tuesday", 9], ["Friday", 7], ["Saturday", 12]], "the days in a week's order, not the alphabet's"
    # groups no column lists: a calculated sheet first, each line's group beside the value it is of, then each group under
    # its own words, by hand; counted, they are listed first; and the contract works each line's group out for itself, so
    # a group moved to a neighbour is refused, on either sheet
    grouped = {"quarter": ("quarter of Day", [["2024-Q1", 3], ["2025-Q1", 2]]), "half_year": ("half-year of Day", [["2024-H1", 3], ["2025-H1", 2]]),
               "week": ("week (from Monday) of Day", [["2024-01-01", 1], ["2024-02-05", 1], ["2024-02-19", 1], ["2025-02-24", 1], ["2025-03-10", 1]]),
               "weekend": ("weekday or weekend of Day", [["Weekday", 2], ["Weekend", 3]]), "years:10": ("decade of Year", [["2010-2019", 1], ["2020-2029", 4]]),
               "width:5": ("range of Score (5 wide)", [["0-4", 2], ["5-9", 3]]), "ranges:..<4|4..8|8..": ("range of Score (<4, 4-8, 8+)", [["<4", 1], ["4-8", 3], ["8+", 1]])}
    for grain, (head, rows) in grouped.items():
        view = sheet(f"count by {grain}", "group_agg")
        lowest = [] if grain in ("quarter", "half_year", "week", "weekend") else ["MIN(Year)" if grain == "years:10" else "MIN(Score)"]     # ranges stand by the lowest number each holds, on their sheet: "110-119" after "20-29"
        assert heads(view) == [head, "number of lines", *lowest] and sorted(row[:2] for row in view["rows"]) == sorted(rows), (grain, heads(view), view["rows"])
        counted = records[f"number of {grain}"][0]
        assert [op["op"] for op in counted] == ["convert", "group_agg", "group_agg"] and heads(counted[1]) == [head, "number of lines"] and heads(counted[2]) == [f"COUNT(DISTINCT {head})"] and counted[2]["rows"] == [[len(rows)]], counted
        views, served = records[f"count by {grain}"]
        beside = views[0]
        assert beside["op"] == "convert" and beside["label"] == head, (grain, beside["op"], beside["label"])
        at = heads(beside).index(head)
        assert heads(beside)[at - 1] == head[head.index(" of ") + len(" of "):].partition(" (")[0], (grain, heads(beside))
        groups = [row[at] for row in beside["rows"]]
        assert sorted([group, groups.count(group)] for group in set(groups)) == sorted(rows), (grain, beside["rows"])
        moved = {"2024-Q1": "2024-Q2", "2024-H1": "2024-H2", "2024-01-01": "2023-12-25", "Weekday": "Holiday", "2010-2019": "2000-2009", "0-4": "10-14", "<4": "<5"}
        held, beside["rows"][0][at] = beside["rows"][0][at], "2030"
        assert any("which is in" in line for line in _census_breaks(views, served, uploads)), (grain, beside["rows"], "a wrong group beside its value passed")
        beside["rows"][0][at] = held
        table = next(shown for shown in views if shown["op"] == "group_agg")
        table["rows"][0][0] = moved.get(table["rows"][0][0], "2030")
        assert any("is no group" in line or "group keys" in line for line in _census_breaks(views, served, uploads)), (grain, table["rows"], "a wrong group passed")
    assert sheet("months with more than one event", "filter")["rows"] == [["2024-02", 2], ["2025-03", 2]] and records["years with one event"][0][-1]["rows"] == [[0]]
    assert records["place of a quarter"][0][-1]["rows"] == [[1]] and records["place of a year"][0][-1]["rows"] == [[1]], "20 points in 2024, 8 in 2025"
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
    # several figures side by side (2026-12-26): one grouping of them all, each under its own head; each of several columns
    # its cells, those of them a limit holds marked 1, and the two in the sheet's order
    teams = records["lines, total and average pay for each team"][0]
    assert [(view["op"], view["label"]) for view in teams] == [("group_agg", "count and total and average"), ("sort", "sorted")], teams
    assert heads(teams[1]) == ["Team", "number of lines", "SUM(Pay)", "AVERAGE(Pay)"] and teams[1]["rows"] == [["Red", 4, 133, 33.25], ["Blue", 3, 145, "48.33333333333333333333"]], teams[1]
    assert records["lowest and highest score"][0][-1]["rows"] == [[2, 9]] and records["first and last day"][0][-1]["rows"] == [["2024-01-05", "2025-03-15"]]
    assert records["lines and total amount by currency"][0][-1]["rows"] == [["USD", 3, 10], ["EUR", 1, 2]] and records["total score and average bonus by year"][0][-1]["rows"][1] == [2025, 8, 7]
    below = records["lines below 5 in each of score and bonus"][0]
    assert [view["op"] for view in below] == ["filter", "convert", "group_agg", "sort"] and heads(below[1]) == ["column", "cell", "cell < 5"], [(view["op"], heads(view)) for view in below]
    assert below[1]["rows"][:3] == [["Score", 7, 0], ["Bonus", 2, 1], ["Score", 4, 1]] and heads(below[3]) == ["column", "SUM(cell < 5)"] and below[3]["rows"] == [["Score", 2], ["Bonus", 2]], below
    assert records["lines of at least 6 in each of score and bonus in 2024"][0][-1]["rows"] == [["Score", 2], ["Bonus", 0]], "Ann's 7 and Cy's 9, no Bonus: a column none of whose numbers is held counts 0"
    assert records["average of each of score and bonus"][0][-1]["rows"] == [["Score", "5.6"], ["Bonus", "4.4"]] and records["lowest and highest of each of score and bonus in 2024"][0][-1]["rows"] == [["Score", 4, 9], ["Bonus", 1, 5]]
    # both ends of a ranking: the highest and the lowest each on a sheet, beside every line, then the lines at either
    ends = records["highest and lowest score"][0]
    assert [view["op"] for view in ends] == ["group_agg", "cross", "group_agg", "cross", "filter", "sort"], [(view["op"], view["label"]) for view in ends]
    assert ends[4]["label"] == "where Score is a number and (Score = [MAX(Score)] or Score = [MIN(Score)])" and ends[5]["rows"] == [["Cy", 9], ["Di", 2]], ends[4:]
    totals = sheet("names with the highest and the lowest total score", "filter")
    assert totals["label"] == "where [SUM(Score)] = [MAX(SUM(Score))] or [SUM(Score)] = [MIN(SUM(Score))]" and [row[0] for row in totals["rows"]] == ["Cy", "Di"], totals
    assert records["currencies with the most and the fewest lines"][0][-1]["rows"] == [["USD", 3], ["EUR", 1]] and records["which of score and bonus is highest and which lowest"][0][-1]["rows"] == [["Score", 28], ["Bonus", 22]]
    # ranges stated in thousands over figures in thousands are named in the column's own figures
    ranged = records["staff by range of pay in thousands"][0]
    assert ranged[0]["label"] == "range of Pay (<30, 30-50, >50)" and [row[-1] for row in ranged[0]["rows"]] == ["30-50", "30-50", "<30", "30-50", "30-50", "<30", ">50"], ranged[0]
    assert ranged[-1]["rows"] == [["<30", 2], ["30-50", 4], [">50", 1]] and [row[0] for row in records["average pay by range of pay in thousands"][0][-1]["rows"]] == ["<30", "30-50", ">50"]
    # either of two ranges, two days of a line, and a line's day against a named line's
    kept = sheet("count where in either of two ranges", "filter")
    assert kept["label"] == "where ((Score >= 2 and Score <= 4) or (Score >= 7 and Score <= 9))" and [row[0] for row in kept["rows"]] == ["Ann", "Bob", "Cy", "Di"], kept
    assert sheet("count where closed on or before the day it opened", "filter")["label"] == "where Closed <= Opened" and sheet("count where closed on or before the day it opened", "filter")["rows"] == [["k4", "2024-09-20", "2024-09-15"]]
    assert {title: records[f"count where {title}"][0][-1]["rows"][0][0] for title in ("closed after the day it opened", "closed on the day it opened", "closed on another day than the day it opened", "after bob's day", "on or before bob's day",
                                                                                     "on bob's day", "on another day than bob's day", "seen before bob", "seen after its day", "seen on its day")} == dict(zip(
        ("closed after the day it opened", "closed on the day it opened", "closed on another day than the day it opened", "after bob's day", "on or before bob's day", "on bob's day", "on another day than bob's day", "seen before bob", "seen after its day",
         "seen on its day"), (2, 0, 3, 3, 1, 0, 4, 1, 0, 4))), "k3 was never closed, Bo never seen, and Bob is not held against himself"
    # one total over another: the two side by side, the one over the other beside them, then the groups in the sheet's own
    # order, or the top one alone; the different values of a group under a head of their own; the larger of two totals in
    # two units, each in full, 1 where the first is above, which the Result says by its name; a condition's own figure
    ratio = records["score over bonus for each name"][0]
    assert [(view["op"], view["label"]) for view in ratio] == [("group_agg", "total"), ("convert", "calculated"), ("sort", "sorted")] and heads(ratio[1]) == ["Name", "SUM(Score)", "SUM(Bonus)", "[SUM(Score)] / [SUM(Bonus)]"], ratio
    assert ratio[2]["rows"] == [["Ann", 3.5], ["Bob", "0.8"], ["Cy", 9], ["Di", 0.25], ["Bo", 1]], ratio[2]
    last = {title: records[title][0][-1]["rows"] for title in ("score over bonus in 2024", "name with the highest score over bonus", "different names by year", "staff, different languages and lowest pay for each team", "staff, different teams and highest pay",
                                                               "teams with the most different languages", "year with the highest lowest bonus", "team with the lowest highest pay")}
    assert list(last.values()) == [[[2.5]], [["Cy", 9]], [[2024, 3], [2025, 2]], [["Red", 4, 3, 24], ["Blue", 3, 3, 39]], [[7, 2, 61]], [["Blue", 3], ["Red", 3]], [[2025, 6]], [["Red", 50]]], last
    assert heads(sheet("staff, different languages and lowest pay for each team", "sort")) == ["Team", "number of lines", "COUNT(DISTINCT Languages)", "MIN(Pay)"]
    larger, smaller = "larger of score in millions and bonus in thousands", "smaller of score in thousands and bonus in millions in 2024"
    in_full = "([SUM(Score)] * 1000000) - ([SUM(Bonus)] * 1000)"
    assert heads(records[larger][0][-1]) == [f"(({in_full}) > 0) - (({in_full}) < 0)"] and [records[title][0][-1]["rows"] for title in (larger, smaller)] == [[[1]], [[-1]]], records[larger][0][-1]
    named = [_response(catalog, program, _served_record(catalog, program))["result"]["rows"] for title, program in cases if title in (larger, smaller)]
    assert named == [[["Score"]], [["Score"]]], named
    both, either = "Score is a number and Bonus is a number", "(Score is a number or Bonus is a number)"     # a product and a share need both cells, a difference one of them
    for title, held, figure, lines in (("bonus percent of score is above 0.1", both, "((Score * Bonus) / 100) > 0.1", 4), ("score less bonus is over half of score", f"{both} and Score != 0", "((Score - Bonus) / Score) > 0.5", 2),
                                       ("score in thousands less bonus is below 5000", either, "((Score * 1000) - Bonus) < 5000", 2), ("score in thousands is above bonus in millions", either, "((Score * 1000) - (Bonus * 1000000)) > 0", 0)):
        kept = sheet(f"count where {title}", "filter")
        assert (kept["label"], kept["lines"]) == (f"where {held} and {figure}", lines) and records[f"count where {title}"][0][-1]["rows"] == [[lines]], kept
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
    for wrong in ("April", 3):     # March 2025 has two days, April none; the month's number is no name of it
        views, served = copy.deepcopy(records["the month of any year with the most events"])
        views[0]["rows"][2][0] = wrong
        assert _census_breaks(views, served, uploads), f"a month shown as {wrong} passed"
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
    # how many different values of another column each group holds, by hand over the trips below 50 miles: a and c start
    # north and end north and south; b starts south and ends north, e ends nowhere
    by_hand = {"different end zones of each zone": [["north", 2], ["south", 1]], "different names of each month": [["2024-01", 1], ["2024-02", 2], ["2025-03", 2]], "different scores of each quarter": [["2024-Q1", 3], ["2025-Q1", 2]],
               "zone with the most different end zones": [["north", 2]], "zone with the fewest different end zones": [["south", 1]], "how many end zones that zone has": [[2, "north"]],
               "two zones with the most different end zones": [["north", 2], ["south", 1]], "zones of more than one end zone": [[1]], "which zones have one end zone": [["south"]], "zones of at least 2 end zones": [[2]],
               "any zone of more than 2 end zones": [["No"]], "average different end zones of a zone": [[2]]}
    # and a figure worked out of two: 2 of the 5 trips and 5.5 of the 122.5 miles start north, 3 and 117 south; b's 10 and
    # d's 100 are over 9; on the 5th a drove 2.5 and b 10, on the 6th c drove 3
    north_south = lambda north, south: [["north", north], ["south", south]]     # noqa: E731
    by_hand |= {"share of all trips, by zone": north_south(0.4, 0.6), "share of all miles, by zone": north_south(5.5 / 122.5, 117 / 122.5), "share of its trips over 9 miles, by zone": north_south(0, 2 / 3),
                "share of its miles on trips over 9, by zone": north_south(0, 110 / 117), "longest less shortest, by zone": north_south(0.5, 93), "average less the overall one, by zone": north_south(-21.75, 14.5),
                "miles of the 5th less the 6th, by zone": north_south(-0.5, 10), "change from the 5th to the 6th, by zone": north_south(0.2, -1), "zone of the highest change from the 5th to the 6th": [["north", 0.2]],
                "zone of the highest share of its trips over 9 miles": [["south", 2 / 3]], "bonus over score, by year": [["2024", 0.4], ["2025", 1.75]], "margin of score on bonus, by year": [["2024", 0.6], ["2025", -0.75]],
                "lowest margin of score on bonus of a year": [[-0.75, "2025"]], "share of its trips over 9 miles, from the south": north_south(0, 1), "two zones of the longest less shortest": [["south", 93], ["north", 0.5]]}
    # one total over another: 28 points and 22 of bonus in all, 20 and 8 in 2024, 8 and 14 in 2025; Cy's 8 of 9 the best; and a line's own, of which 5/7, -1/4, 8/9, -3 and 0 average
    by_hand |= {"bonus over score": [[22 / 28]], "margin of score on bonus": [[6 / 28]], "margin of score on bonus, in 2024": [[0.6]], "name of the highest margin of score on bonus": [["Cy", 8 / 9]], "margin of 2024 less the whole one": [[0.6 - 6 / 28]],
                "average margin of score on bonus of a line": [[(5 / 7 - 1 / 4 + 8 / 9 - 3) / 5]], "score and bonus over mixed": [[50 / 42]], "score and bonus over mixed, by year": [["2024", 28 / 12], ["2025", 22 / 30]]}
    # and by the moments the trips' cells write: b, then a, started on the 5th, c on the 6th, d and e together at ten on the 7th
    fifth, tenth = "2024-01-05 23:50:00", "2024-01-07 10:00:00"
    by_hand |= {"last trip to start": [["d", tenth], ["e", tenth]], "first trip to start": [["b", "2024-01-05 08:00:00"]], "second trip to start": [["a", fifth]], "last trip of the 5th": [["a", fifth]],
                "start of the longest trip": [[tenth, 100]], "when trip a started": [[fifth]], "when trip a started and ended": [[fifth, "2024-01-06 00:20:30"]], "different starts in the north": [[fifth], ["2024-01-06 08:00:00"]],
                "latest start": [[tenth]], "earliest start in the north": [[fifth]], "latest start of each zone": north_south("2024-01-06 08:00:00", tenth),
                "first start of each day": [["2024-01-05", "2024-01-05 08:00:00"], ["2024-01-06", "2024-01-06 08:00:00"], ["2024-01-07", tenth]], "last trip of each zone to start": [["north", "c", "2024-01-06 08:00:00"], ["south", "d", tenth], ["south", "e", tenth]],
                "whether the first trip was b": [["Yes"]], "hours from the first start to the last": [[50]], "minutes from the first start to the last": [[3000]], "weeks from the first start to the last": [[50 / 168]],
                "weeks from the first start to the last, by the day": [[2 / 7]], "days from the first start to the last": [[2]], "size of the hours from the last start to the first": [[50]],
                "second to last trip as listed": [["d"]], "third trip as listed": [["c"]], "second to last trip in the north as listed": [["a"]], "second to last trip of each zone as listed": north_south("a", "d")}
    # and by heading, each over its lines as this sheet's compile reads them, its subtotals among them: East 1 USD,
    # West 2 EUR and 3 under Steel; North 4 USD, South 5 USD, 9 and 12 under Concrete
    steel_concrete = lambda steel, concrete: [["Steel", *steel], ["Concrete", *concrete]]     # noqa: E731
    by_hand |= {"highest amount under each heading": steel_concrete([3], [12]), "dollar desks under each heading": steel_concrete([1], [2]), "different currencies under each heading": steel_concrete([2], [1]),
                "heading with the highest dollar total": [["Concrete", 9]], "top dollar desk under each heading": [["Concrete", "South", 5], ["Steel", "East", 1]],
                "top currency under each heading": [["Concrete", "USD", 9], ["Steel", "EUR", 2]], "dollar desks with their heading": [["Steel", "East"], ["Concrete", "North"], ["Concrete", "South"]]}
    # and by the ranges a question states on a column's own scale: discounts of 5, 10, 12.5, 30 and 41%, calls of 4:00,
    # 5:00, 12:30, 31:10 and 1:10:00, and one of neither
    by_hand |= {"calls by range of discount": [["<10%", 1], ["10%-25%", 2], [">25%", 2]], "calls by how long they took": [["<0:05:00", 1], ["0:05:00-0:15:00", 2], [">0:15:00", 2]],
                "Dana's calls by length": [["<0:05:00", 1], ["0:05:00-0:15:00", 1], [">0:15:00", 1]], "average length by range of discount": [["<10%", "4:00"], ["10%-25%", "8:45"], [">25%", "50:35"]],
                "range of discount with the longest call": [[">25%", "1:10:00"]], "range of length with the most calls": [["0:05:00-0:15:00", 2], [">0:15:00", 2]]}
    for title, expected in by_hand.items():
        assert _same(shown[title]["rows"], expected), (title, shown[title]["rows"])
    # a sheet of lines read by their heading shows it before the table's own columns, and a total's sheet names each:
    # production showed the totals alone, "MAX(Amount)" over 12 and 3, until 2026-12-25
    assert heads(sheet("top dollar desk under each heading", "filter")) == ["§", "Desk", "Amount", "Currency"] and heads(sheet("highest amount under each heading", "group_agg")) == ["§", "MAX(Amount)"]
    assert all("§" not in heads(view) for title in ("sum where on line", "total by currency", "count where equals") for view in records[title][0]), "a sheet no heading is read on"
    # a sheet of lines shows each day with the time its cell writes: two trips "2024-01-05" stood under the last of the
    # 5th, and 9 to 17 kept lines whose hour no sheet held
    column = lambda title, op, head: [row[heads(sheet(title, op)).index(head)] for row in sheet(title, op)["rows"]]     # noqa: E731
    assert column("last trip of the 5th", "filter", "Start") == ["2024-01-05 23:50", "2024-01-05 08:00"] and column("last trip of the 5th", "filter", "End") == ["2024-01-06 00:20:30", "2024-01-05 09:30:00"], sheet("last trip of the 5th", "filter")
    assert column("count where in a part of the day", "filter", "Seen") == ["2024-02-10 09:15", "2025-03-01 09:40"] and column("count where equals", "filter", "Seen") == ["2024-02-10 09:15"]
    assert column("trips of more than an hour", "filter", "End") == ["2024-01-05 09:30:00", "2024-01-09 11:00:00"], "a column that writes seconds shows them"
    # the top group's figure stands first on the Result, and every sheet still heads each column by what it holds
    figures, overlaid = _served_record(catalog, dict(cases)["how many end zones that zone has"])["views"][-2:]
    assert heads(figures) == ["Zone", "number of different End zone"] and overlaid["columns"] == ["number of different End zone", "Zone"] and overlaid["sheet_columns"][0] == "COUNT(DISTINCT End zone)", (figures, overlaid)
    # each rule of these sheets refuses its own damage: a calculated figure and the Result changed together, a figure over
    # lines its heading leaves out, a group's different values counted one too many, and a group under another's spelling
    def damaged(title, change):
        views, served = copy.deepcopy(records[title])
        change({view["op"]: view for view in views}, views[-1])
        return _census_breaks(views, served, uploads)

    def set_cell(view, row, column, value):
        view["rows"][row][column] = value

    ranged = lambda by, row, value: set_cell(by["convert"], row, [at for at, head in enumerate(heads(by["convert"])) if head.startswith("range of ")][0], value)     # noqa: E731
    refused = {"a discount of 12.5% among those over a quarter": ("calls by range of discount", lambda by, last: ranged(by, 2, ">25%")), "a call of 12:30 among those under five minutes": ("calls by how long they took", lambda by, last: ranged(by, 2, "<0:05:00")),
               "the shortest calls for the longest": ("range of discount with the longest call", lambda by, last: (set_cell(by["topn"], 0, 0, "<10%"), last.update(rows=[["<10%", "4:00"]]))),
               "a share of 0.9 on the calculated sheet and the Result": ("share of its trips over 9 miles, by zone", lambda by, last: (set_cell(by["convert"], 1, -1, 0.9), set_cell(last, 1, -1, 0.9))),
               "3 trips over 9 miles of the south's 2": ("share of its trips over 9 miles, by zone", lambda by, last: set_cell(by["group_agg"], 1, [at for at, head in enumerate(heads(by["group_agg"])) if " where " in head][0], 3)),
               "two different end zones of the south's one": ("different end zones of each zone", lambda by, last: (set_cell(by["group_agg"], 1, -1, 2), set_cell(last, 1, -1, 2))),
               "a zone no line writes so": ("different end zones of each zone", lambda by, last: (set_cell(by["group_agg"], 0, 0, "NORTH"), set_cell(last, 0, 0, "NORTH"))),
               "eight in the morning for the last trip of a day": ("last trip of the 5th", lambda by, last: last.update(rows=[["b", "2024-01-05 08:00"]])),
               "another time of the same day": ("last trip of the 5th", lambda by, last: set_cell(last, 0, 1, "2024-01-05 23:51")),
               "a kept line at another time": ("last trip of the 5th", lambda by, last: set_cell(by["filter"], 1, 1, "2024-01-05 09:00")),
               "a zone's last start an hour early": ("latest start of each zone", lambda by, last: (set_cell(by["group_agg"], 0, 1, "2024-01-06 07:00"), set_cell(last, 0, 1, "2024-01-06 07:00"))),
               "51 hours of the sheet's 50": ("hours from the first start to the last", lambda by, last: (set_cell(by["convert"], 0, -1, 51), set_cell(last, 0, 0, 51))),
               "hours told as days": ("size of the hours from the last start to the first", lambda by, last: (set_cell(by["convert"], 0, -1, 2), set_cell(last, 0, 0, 2))),
               "the last line for the second to last": ("second to last trip in the north as listed", lambda by, last: last.update(rows=[["c"]])),
               "two headings' figures the other way round": ("highest amount under each heading", lambda by, last: (by["group_agg"]["rows"].reverse(), set_cell(by["group_agg"], 0, 0, "Steel"), set_cell(by["group_agg"], 1, 0, "Concrete"), last.update(rows=[["Steel", 12], ["Concrete", 3]]))),
               "a desk kept under the other heading": ("top dollar desk under each heading", lambda by, last: set_cell(by["filter"], 0, 0, "Concrete")),
               "the best desk of a heading named for another": ("top dollar desk under each heading", lambda by, last: last.update(rows=[["Concrete", "South", 5], ["Steel", "South", 5]])),
               "a heading no row of the sheet writes": ("heading with the highest dollar total", lambda by, last: (set_cell(by["topn"], 0, 0, "Timber"), last.update(rows=[["Timber", 9]])))}
    for title, (form, change) in refused.items():
        assert not damaged(form, lambda by, last: None) and damaged(form, change), title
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
    # the two weekdays, hours, months and years at the top, each by its name beside its own figure: another in its place is refused
    for title, held in (("two weekdays with the lowest average bonus", [["Tuesday", 1], ["Friday", 2]]), ("two hours with the most events", [[9, 2], [8, 1]]),
                        ("two months with the most events", [["2024-02", 2], ["2025-03", 2]]), ("two years with the highest total score", [[2024, 20], [2025, 8]])):
        assert sheet(title, "topn")["rows"] == held, (title, sheet(title, "topn")["rows"])
    views, served = records["two weekdays with the lowest average bonus"]
    views[-1]["rows"][1] = next(list(row) for row in views[0]["rows"] if row[0] == "Saturday")
    assert any("which its order does not put among lines 1 to 2" in line for line in _census_breaks(views, served, uploads)), _census_breaks(views, served, uploads)
    views, served = records["count where longer than"]
    kept = views[0]["rows"]
    assert [row[0] for row in kept] == ["Ann", "Bob"], kept
    kept[1] = next(list(row) for row in records["count where compare"][0][0]["rows"] if row[0] == "Cy")     # the upload's own line, of two letters
    assert any("not the lines of" in line for line in _census_breaks(views, served, uploads)), _census_breaks(views, served, uploads)
    views, served = records["how many are above 5 in the score and in the bonus"]
    calculated = next(view for view in views if view["op"] == "convert")
    assert heads(calculated)[-1] == "cell > 5" and calculated["rows"][0][-2:] == [7, 1], calculated["rows"][0]
    calculated["rows"][0][-1] = 0
    assert any("'cell > 5' reads 0 where its line gives 1" in line for line in _census_breaks(views, served, uploads)), _census_breaks(views, served, uploads)
    print(f"  PASS  all {len(cases)} program forms read in the request's words, and the census refuses a trail damaged each way")


def test_every_figure_told_in_a_size_is_the_plain_one_over_it() -> None:
    """Every ranking and breakdown of the census, and every program of one number, told in millions of a sheet in thousands,
    against the same program as the sheet writes it: the same rows in the same order, each figure a size is said of
    (units.sized_figures) a thousandth of it, every other cell and figure as it was, by the database and by the program the
    person can run, and as the answer gives them; the heads name the size over those figures alone. A rate beside the total
    it is made of was worked out of the total in the size until this read them all (2026-12-28). Negative: a program no size
    is said of refuses one or has no such figure."""
    from engine.program.execute import answered, run, run_dual
    from engine.program.language import Agg, Breakdown, Calc, Rank, Show, Stated
    from engine.program.output import answer_columns
    from engine.program.units import sized_figures
    catalog, _uploads, cases = _census()
    tables = RequestTables(catalog)
    told, untold, broken = 0, 0, []

    def same(cell, other, factor) -> bool:
        try:
            return abs(float(cell) * factor - float(other)) <= 1e-9 * max(1.0, abs(float(other)))
        except (TypeError, ValueError):
            return cell == other
    for title, program in cases:
        if not isinstance(program, (Rank, Breakdown, Agg, Show, Calc)) or getattr(program, "power", 0):
            continue
        said = sized_figures(program, catalog)
        if not any(said):
            untold += 1
            continue
        told += 1
        lists = isinstance(program, (Rank, Breakdown))
        sized = dataclasses.replace(program, power=6, written=3) if lists else Stated(program, power=6, unit=3)
        plain = run(program, tables).rows
        ways = [("by the database", plain, run(sized, tables).rows), ("by the program", plain, run_dual(sized, tables).rows)]
        if lists:
            turned = lambda rows: [row[::-1] for row in rows] if isinstance(program, Rank) and program.figure else rows     # noqa: B023, E731
            ways.append(("as answered", turned(answered(program, plain, catalog)), turned(answered(sized, ways[0][2], catalog))))
            heads = [f"{head} (in millions)" for head in answer_columns(program, catalog)]
            kept = [head for head, over in zip(answer_columns(sized, catalog), heads) if head == over]
            broken += [f"{title}: heads {answer_columns(sized, catalog)}"] if len(kept) != sum(said) else []
        for way, rows, others in ways:
            first = len(rows[0]) - len(said) if rows else 0
            if len(rows) != len(others) or any(len(row) != len(other) or not all(same(cell, held, 0.001 if at >= first and said[at - first] else 1) for at, (cell, held) in enumerate(zip(row, other))) for row, other in zip(rows, others)):
                broken.append(f"{title}, {way}: {rows[:3]} {others[:3]}"[:300])
    assert not broken and told > 400 and untold > 40, (told, untold, broken[:6])


def test_the_sheets_of_a_figure_in_a_size_say_what_they_hold() -> None:
    """Three sheets the census of the forms found once lists were told in a size (2026-12-28), by hand from the events'
    scores 7, 4, 9, 2 and 6: the different scores in thousands stand on a sheet that says what they are, where it had a
    column of no record; the branch of a count of the latest year's lines is no "anchor 1"; and the top line by a worked-out
    figure, ties Z to A, shows Name once, where a second one stood blank. Contrast: Bob's score beside each line's own is a
    column of its own, though both are the scores."""
    catalog, uploads, cases = _census()
    held = dict(cases)

    def sheets(title) -> dict:
        trail = _trail_run(catalog, held[title])
        response = _response(catalog, held[title], _served_record(catalog, held[title], trail))
        assert not _census_breaks(response["views"], response, uploads), title
        return {view["label"]: view for view in response["views"]}
    second = sheets("second highest of the scores, in 10^3")
    once = second["each Score / 1000 once"]
    assert sorted(float(row[0]) for row in once["rows"]) == [0.002, 0.004, 0.006, 0.007, 0.009] and once["columns"] == ["Score (in thousands)"], once
    assert [float(row[0]) for row in second["top results"]["rows"]] == [0.007] and all(badge["kind"] == "derived" for badge in once["column_provenance"])
    assert not any("anchor" in label for label in sheets("count where in its latest year, in hundreds"))
    tied = sheets("top line by profit, a tie Z to A")["result"]
    assert tied["columns"].count("Name") == 1 and all(None not in row for row in tied["rows"]), tied["columns"]
    beside = next(view for view in sheets("place of bob by score").values() if view["op"] == "cross")
    assert len(beside["rows"]) == 5 and {str(row[-1]) for row in beside["rows"]} == {"4"} and "Bob" in beside["columns"][-1], (beside["columns"], beside["rows"])


def test_an_answer_held_against_other_lines_comes_with_its_sheets() -> None:
    """"After April, which month had the biggest change?", "how many records are in the dataset" on a sheet with lines for the
    whole state, "the longest streak above the average": each was worked out and then shown as an error, its sheets being
    refused (a size beside another line's figure, a table no column is read of, a run held against other lines); until
    2026-12-29, live too. By hand from the events: scores 7, 4, 9, 2 and 6, each bonus less its score -5, 1, -8, 6 and 0,
    their average score 5.6, Di and Bo the latest year's. And what those sheets say: a figure beside two other lines' is
    headed by its own line alone, a condition named inside another is named whole, the months of the lines before Bob's day
    are months of Day, and a tie read Z to A shows each name once."""
    catalog, uploads, cases = _census()
    held = dict(cases) | {title: dataclasses.replace(dict(cases)["month with most events"], where=dict(cases)["events before Bob's"].where) for title in ("month with most events before bob",)}

    def sheets(title) -> list:
        trail = _trail_run(catalog, held[title])
        response = _response(catalog, held[title], _served_record(catalog, held[title], trail))
        assert not (broken := _census_breaks(response["views"], response, uploads)), (title, broken)
        return response["views"]
    for title, answer in (("size of the change of those above bob", 13), ("largest change of those above the average", "Cy"), ("the change after bob by its size", 1),
                          ("name with the largest change by size in the latest year", "Di"), ("top scorer by size of those above bob, a tie Z to A", "Cy"), ("every line of the sheet, its summary lines among them", 5),
                          ("longest run in the latest year", 2), ("longest run above di", 3), ("lines after bob that score above di", 2), ("the line after the first one above the average", "Bob"),
                          ("month with most events before bob", "2024-01")):
        last = sheets(title)[-1]
        assert len(last["rows"]) == 1 and str(last["rows"][0][0]) == str(answer), (title, last["columns"], last["rows"])
    tied = sheets("top scorer by size of those above bob, a tie Z to A")[-1]
    assert tied["columns"].count("Name") == 1 and None not in tied["rows"][0], (tied["columns"], tied["rows"])
    run = sheets("longest run above di")[-1]
    assert (run.get("sheet_columns") or run["columns"]) == ["most lines in a row where Score > [Score where Name = 'Di'] and (Name is empty or Name != 'Di')"], run
    placed = sheets("lines after bob that score above di")
    after = [view["label"] for view in placed]
    assert after[-2] == ("where row position > [row position where Name = 'Bob'] and (Name is empty or Name != 'Bob') and Score > [Score where Name = 'Di'] "
                         "and (Name is empty or Name != 'Di')"), after
    # Di's score stands beside each line, and Bob's place nowhere: another figure there is refused, and so is his name over hers
    [beside] = [view for view in placed if view["op"] == "cross"]
    title, owed_of = "lines after bob that score above di", _served_record(catalog, held["lines after bob that score above di"])
    said = beside.get("sheet_columns") or beside["columns"]
    assert said[-1] == "Score where Name = 'Di'" and {row[-1] for row in beside["rows"]} == {2}, (said, beside["rows"])
    for wrong in ({"rows": [[*row[:-1], 4] for row in beside["rows"]]}, {"sheet_columns": [*said[:-1], "Score where Name = 'Bob'"]}, {"rows": beside["rows"][:-1]}):
        damaged = [{**view, **wrong} if view is beside else view for view in placed]
        assert any(beside["name"] in line for line in _census_breaks(damaged, _response(catalog, held[title], owed_of) | {"views": damaged}, uploads)), wrong
    first = [view["label"] for view in sheets("the line after the first one above the average")]
    assert "where row position > [row position where Score > [AVERAGE(Score)]]" in first and not any("anchor" in label for label in first), first
    months = next(view for view in sheets("month with most events before bob") if view["op"] == "group_agg")
    assert "month of Day" in (months.get("sheet_columns") or months["columns"]), months["columns"]


def test_every_form_can_be_laid_out_beside_every_condition() -> None:
    """Each kind of program planned as sheets beside a condition of each form and an absence, and each kind of condition beside
    a program of each form: the census runs each alone, or a condition under a count and a listing, so a size, a count of
    every line and a longest run that could not be laid out beside a figure of other lines were an error for the person and
    seen by no suite (241 of these pairs, 2026-12-29). A kind: a form, its figure and its switches; a condition,
    how it compares and what with."""
    from engine.program import names as N
    from engine.program.language import Agg, Breakdown, Col, Groups, Rank, Show, Size
    from engine.program.lowering import to_plan

    catalog, _uploads, cases = _census()

    def kind(node, *left_out) -> tuple:
        held = [type(node).__name__]
        for field in dataclasses.fields(node):
            value = getattr(node, field.name)
            if field.name not in left_out:
                held.append((field.name, type(value).__name__ if dataclasses.is_dataclass(value) or not isinstance(value, (str, bool)) else value if field.name in SAID or isinstance(value, bool) else "text"))
        return tuple(held)
    SAID = {"function", "entity", "op", "way", "own", "of", "anchor", "grain", "step", "tie", "end", "quantifier"}
    forms = [part for _title, program in cases for part in _parts(program) if isinstance(part, (Agg, Rank, Show, Breakdown, Groups))]
    bases, conditions, absences = {}, {}, {}
    for one in forms:
        variants = [one]
        for switch in ("magnitude", "by_size", "summaries"):
            if any(field.name == switch for field in dataclasses.fields(one)):
                try:
                    variants.append(dataclasses.replace(one, **{switch: True}))
                except (ValueError, TypeError):
                    pass
        if isinstance(one, (Agg, Rank, Breakdown)) and isinstance(one.measure, Col):
            try:
                variants.append(dataclasses.replace(one, measure=Size(one.measure)))
            except (ValueError, TypeError):
                pass
        for variant in variants:
            bases.setdefault((variant.table, kind(variant, "table", "where", "level", "count", "nth", "places", "power", "written", "per", "threshold", "value")), variant)
        for condition in one.where:
            conditions.setdefault(one.table, {}).setdefault(kind(condition), condition)
        if getattr(one, "absent", None) is not None:
            absences.setdefault(kind(one.absent), one.absent)
    pairs = [(one, dict(where=(*one.where, condition))) for one in bases.values() for condition in {type(held): held for held in reversed(conditions.get(one.table, {}).values())}.values()]
    pairs += [(one, dict(where=(*one.where, condition))) for one in {(held.table, type(held)): held for held in reversed(bases.values())}.values() for condition in conditions.get(one.table, {}).values()]
    pairs += [(one, more) for one in bases.values() for more in ({}, *(dict(absent=absent) for absent in absences.values() if getattr(one, "absent", one) is None))]
    laid, refused = 0, []
    for one, more in pairs:
        try:
            program = dataclasses.replace(one, **more)
        except (ValueError, TypeError):
            continue
        try:
            to_plan(program, catalog, "t")
            laid += 1
        except Exception as error:      # noqa: BLE001 - every form that cannot be laid out, and why
            refused.append((type(error).__name__, str(error)[:90], program))
    assert not refused, (len(refused), laid, refused[:3])
    assert laid > 5000 and N.LONGEST_RUN in {getattr(one, "function", None) for one in bases.values()}, laid


def _alike(tabs, name="book"):
    """(catalog, the uploads) of a workbook of ``tabs`` ({name: rows, the header first}), compiled with no API."""
    from engine.program.answer import prepare
    from engine.sheet import workbook_from_json

    _use_fake_reader()
    prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(workbook_from_json({"name": name, "tabs": [{"name": tab, "rows": rows} for tab, rows in tabs.items()]})))
    return prepared.catalog, [{"name": tab, "columns": [str(cell) for cell in rows[0]], "rows": [["" if cell is None else str(cell) for cell in row] for row in rows[1:]]} for tab, rows in tabs.items()]


def test_an_answer_over_sheets_alike_starts_with_the_sheet_that_combines_them() -> None:
    """An answer read over several sheets of one layout starts with one ``combined`` sheet: every line of each, one under
    another, the tab it came from before its cells, and the later sheets read that one. Until 2026-12-25 "the total of
    Amount on Aston and Bexley together" showed one sheet, 125, said to be made from Aston, whose own amounts total 80,
    and Bexley on no sheet at all; 13 of the 1,342 readable benchmark questions are answered over sheets alike. Here a
    total, a kept total, a figure for each tab, the best line and the best clerk of each, and one tab's total less the
    other's, each by hand; the two sides of that calculation read one combined sheet. Contrast: an answer read off one
    of the tabs reads that tab and nothing combined, as does one over two blocks of a single tab; and the contract
    refuses a line under the other tab's name, one left out, one no tab holds, and a trail that reads one tab alone."""
    from engine.program.language import Agg, Breakdown, Calc, Col, Compare, DateOf, Equals, Rank, Show
    from engine.program.names import ENTITY_GROUP, ENTITY_LINE, GE, HIGHEST, MAX, MINUS, SUM

    head = ["Sale", "Sold", "Clerk", "Amount"]
    tabs = {"Aston": [head, ["s1", "2024-01-05", "Ann", 10.0], ["s2", "2024-02-06", "Bo", 40.0], ["s3", "2024-01-09", "Ann", 30.0]],
            "Bexley": [["Clerk", "Sale", "Sold", "Amount"], ["Cy", "s4", "2024-03-05", 25.0], ["Bo", "s5", "2024-02-16", 5.0], ["Cy", "s6", "2024-03-01", 15.0]]}
    catalog, uploads = _alike(tabs)
    both = next(table for table in catalog.tables if table.merges_tabs)
    assert both.sheets == ("Aston", "Bexley") and both.sheet_name == "Aston + Bexley", both.sheets
    tab, sale, sold, clerk, amount = (Col(both.id, position) for position in range(5))
    assert [both.column_name(position) for position in range(5)] == ["Tab", *head], "the second tab's columns, in another order, joined to the first's"
    at_least_10 = (Compare(amount, GE, 10.0),)
    branch = lambda name: Agg(SUM, amount, both.id, (Equals(tab, name),))     # noqa: E731
    cases = {"total": (Agg(SUM, amount, both.id), ["join", "group_agg"], [[125]]), "total of 10 or more": (Agg(SUM, amount, both.id, at_least_10), ["join", "filter", "group_agg"], [[120]]),
             "highest of each tab": (Breakdown(MAX, amount, both.id, (tab,)), ["join", "group_agg", "sort"], [["Aston", 40], ["Bexley", 25]]),
             "latest sale of each tab": (Rank(ENTITY_LINE, both.id, HIGHEST, (), DateOf(sold), (sale,), each=tab), ["join", "topn"], [["Aston", "s2", "2024-02-06"], ["Bexley", "s4", "2024-03-05"]]),
             "best clerk of each tab, by sales of 10 or more": (Rank(ENTITY_GROUP, both.id, HIGHEST, at_least_10, amount, key=clerk, function=SUM, each=tab), ["join", "filter", "group_agg", "topn"],
                                                                 [["Aston", "Ann", 40], ["Aston", "Bo", 40], ["Bexley", "Cy", 40]]),
             "sales of 10 or more": (Show(both.id, (sale,), at_least_10, listing=True), ["join", "filter", "group_agg", "sort"], [["s1"], ["s2"], ["s3"], ["s4"], ["s6"]])}
    records = {}
    for title, (program, ops, rows) in cases.items():
        served = _served_record(catalog, program)
        assert not _census_breaks(served["views"], served | {"deterministic": _owed_of(program, catalog, served)}, uploads), (title, _census_breaks(served["views"], served | {"deterministic": _owed_of(program, catalog, served)}, uploads))
        combined, *later = served["views"]
        assert [view["op"] for view in served["views"]] == ops and _same(served["views"][-1]["rows"], rows), (title, [view["op"] for view in served["views"]], served["views"][-1]["rows"])
        headers, lines = _sheet(combined)
        assert combined["inputs"] == ["Aston", "Bexley"] and headers == [("", "Tab"), *(("Aston + Bexley", name) for name in head)] and combined["label"] == "join Aston + Bexley", (title, combined["inputs"], headers, combined["label"])
        assert [row[:2] for row in lines] == [["Aston", "s1"], ["Aston", "s2"], ["Aston", "s3"], ["Bexley", "s4"], ["Bexley", "s5"], ["Bexley", "s6"]], lines
        assert not {name for view in later for name in view["inputs"]} & {"Aston", "Bexley"}, (title, [view["inputs"] for view in later])
        records[title] = (program, served)
    less = Calc(branch("aston"), MINUS, branch("bexley"))
    served = _served_record(catalog, less)
    assert not _census_breaks(served["views"], served | {"deterministic": _owed_of(less, catalog, served)}, uploads), _census_breaks(served["views"], served | {"deterministic": _owed_of(less, catalog, served)}, uploads)
    assert [view["op"] for view in served["views"]].count("join") == 1 and _same(served["views"][-1]["rows"], [[35]]), "80 less 45, both sides off one combined sheet"

    # one tab's own answer, and two blocks of one tab, combine nothing
    aston = next(table for table in catalog.tables if not table.merges_tabs and table.tab == "Aston")
    own = Agg(SUM, Col(aston.id, 3), aston.id)
    served = _served_record(catalog, own)
    assert [view["op"] for view in served["views"]] == ["group_agg"] and served["views"][0]["inputs"] == ["Aston"] and _same(served["views"][0]["rows"], [[80]]), served["views"]
    assert not _census_breaks(served["views"], served | {"deterministic": _owed_of(own, catalog, served)}, uploads)
    blocks, _uploads = _alike({"Sales": [["Item", "Sold", "", "Item", "Sold"], ["pen", 3.0, None, "pen", 7.0], ["cup", 4.0, None, "cup", 1.0], ["map", 5.0, None, "map", 2.0]]})
    merged = next(table for table in blocks.tables if table.kind == "family")
    assert not merged.merges_tabs and merged.column_name(0) == "§" and merged.sheet_name == "Sales", (merged.sheets, merged.column_name(0))
    assert "join" not in [view["op"] for view in _trail_record(blocks, Agg(SUM, Col(merged.id, 2), merged.id))["views"]]

    # columns headed alike but for a number are each their own: the contract held a line's three quarters against its first (2026-12-29)
    quarters, sent = _alike({"Budget": [["Team", "Q1", "Q2", "Q3"], ["Sales", 20.0, 22.0, 24.0], ["Ads", 12.0, 15.0, 9.0]], "Actual": [["Team", "Q1", "Q2", "Q3"], ["Sales", 19.0, 21.0, 25.0], ["Ads", 13.0, 14.0, 11.0]]})
    third = Agg(SUM, Col(next(table.id for table in quarters.tables if table.merges_tabs), 4), next(table.id for table in quarters.tables if table.merges_tabs))
    served = _served_record(quarters, third)
    held = served | {"deterministic": _owed_of(third, quarters, served)}
    assert _same(served["views"][-1]["rows"], [[69]]) and not _census_breaks(served["views"], held, sent), _census_breaks(served["views"], held, sent)
    swapped = copy.deepcopy(served["views"])
    swapped[0]["rows"][0][2:4] = reversed(swapped[0]["rows"][0][2:4])
    assert _census_breaks(swapped, held | {"views": swapped}, sent), "a line's first quarter passed for its second"

    # the contract refuses each damage of the combined sheet
    def damaged(title, change):
        program, served = records[title]
        views = copy.deepcopy(served["views"])
        change(views)
        return _census_breaks(views, {**served, "views": views, "deterministic": _owed_of(program, catalog, served)}, uploads)

    def moved(views):
        views[0]["rows"][0][0] = "Bexley"

    def dropped(views):
        views[0]["rows"].pop()
        views[0]["lines"] -= 1

    def elsewhere(views):
        views[0]["rows"][0][0] = "Camden"

    def alone(views):
        views[0]["inputs"] = ["Aston"]
        views[0]["column_provenance"][0]["inputs"] = ["Aston"]

    def another(views):
        views[0]["rows"][5][4] = "16"

    def without(views):
        views.pop(0)
        views[0]["inputs"] = ["Aston"]

    for name, change in (("a line under the other tab's name", moved), ("a line left out", dropped), ("a line of no tab", elsewhere), ("one tab alone", alone), ("another amount", another), ("no combined sheet", without)):
        assert not damaged("total", lambda views: None) and damaged("total", change), name
    # a trail of one tab alone, sound in itself, under a reading that reads both: only what the reading owes refuses it
    served = _served_record(catalog, own)
    breaks = _census_breaks(served["views"], served | {"deterministic": _owed_of(records["total"][0], catalog, served)}, uploads)
    assert breaks == ["the reading reads ['Aston', 'Bexley'] together; no combined sheet reads each"], breaks
    print("  PASS  an answer over sheets alike starts with the sheet that combines them, each line under its tab, and one tab's own combines nothing")


def _owed_of(program, catalog, record):
    """What the served record says a trail owes and keeps whole, as serving records it (engine/tables.py _run_member)."""
    from engine.program.lowering import owed

    return {"owed": owed(program, catalog), "kept_whole": record["kept_whole"]}


def _sheet_of(name, rows, times="", typed=None, bold=()):
    """(the catalog, the upload) of one made-up sheet, its header the first of ``rows``, as a client sends it; ``times`` what
    its cells of two parts write (engine/sheet/names.py IN_HOURS, OF_DAY), where the column does not show it, ``typed`` the
    days the workbook's loading reads of cells that write them in words, and ``bold`` the rows a client marks as bold."""
    from engine.program.catalog import Catalog
    from engine.sheet import compile_workbook, workbook_from_json

    upload = {"name": name, "columns": rows[0], "rows": rows[1:]}
    if typed is not None or bold:
        tab = {"name": name, "rows": rows, **({"rowStyles": [[row, 1, 1, 0, 0] for row in bold]} if bold else {})}
        return Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [tab]}), typed=typed)), upload
    _use_fake_reader()
    _key, plain = _with_transport(FakeTransport(lambda _name, question, _state: {times: 1.0} if times in question["criteria"] else {}), lambda: prepared_workbook(normalize_tables([upload])))
    return plain.catalog, upload


def _told_of(catalog, program, uploads, damage=None):
    """(what the contract refuses of the sheets a program is served with, the sheets, the checks it made and could not make),
    ``damage`` changing the sheets first."""
    from tests.test_datasets import CHECKED, sheet_contract

    response = _response(catalog, program, _served_record(catalog, program))
    if damage is not None:
        damage(response["views"])
    CHECKED.clear()
    return sheet_contract(response, uploads), response["views"], dict(CHECKED)


def test_the_sheet_contract_holds_every_label_and_formula_to_the_lines_of_its_sheet() -> None:
    """The contract that recomputes an answer's sheets read a filter's label only where it was a plain conjunction of
    columns against literals (99 of the census's 226), and no column a sheet works out, no figure beside lines and no
    absence at all (2026-12-26): "where Closed > Opened" could keep a ticket closed before it was opened, an average of 6.5
    for 5.6 stand beside every line and the lines above 6.5 be kept, a 7 be marked 1 under "cell < 5". Each is recomputed
    now, by the words its sheet shows alone. The groups of a figure worked out of each one's own stand in the order of their
    first lines, on the sheet the grouping reads: held to the sheet between, a ratio for each name in the order of the names
    passed, and in the sheet's own order, the right one, was refused.
    A rounding says its place on its sheet ("round([SUM(Score)], -1)": 30 stood under "round([SUM(Score)])", whose line gives
    28, 2026-12-26), and a cell under it is a whole number of tens and the nearest one: neither 31, 28 nor 20.
    Contrastive: the sheets as they are break nothing, and "where 2019 > 2017" over two columns so named is read by them.
    A blank added to a figure counts 0, as a sheet counts an empty cell.
    Negative: what the contract cannot tell it does not refuse: words of no grammar, a column no sheet shows, a sum beside
    a blank that is itself worked out, a moment where a sheet prints the day alone."""
    import copy
    from decimal import Decimal

    from engine.program.lowering import owed
    from tests.test_datasets import UNKNOWN, _conditions, _formula, _meets, _works

    headers = [("jobs", head) for head in ("Name", "Score", "Bonus", "Start", "End", "Length", "AVERAGE(Score)", "2019", "2017", "Men's size")]
    row = ["Bo Day", "7", None, "2024-02-10 09:15", "2024-02-10 17:40", "4:30", "5.6", "3", "8", "9"]
    for label, right in {
            "Score > 5 and Name = 'Bo Day'": True, "Score > 5 and Name = 'Ann'": False, "(Score < 3 or Score > 6)": True, "(Score < 3 or Score > 8)": False, "Score > Bonus": False, "(Score > Bonus or Score > 6)": True,
            "Name = 'Ann' or (Score >= 2 and Score <= 8)": True, "none of Score > 5 and Bonus > 5": False, "none of Score > 9 and Bonus > 5": True, "at least 1 of Score > 5, Bonus > 5 and Length > 9:00": True,
            "exactly 1 of Score > 5 and Bonus > 5": True, "exactly 2 of Score > 5 and Bonus > 5": False, "Start < End": True, "Start > End": False, "Start >= 2024-02-10 and Start <= 2024-02-10": True, "Start < 2024-02-10": False,
            "Length < 11:41": True, "Name contains 'o d'": True, "Name does not contain 'o d'": False, "Name starts with 'bo '": True, "Name ends with 'y'": True, "Name starts with 'day'": False, "Score > [AVERAGE(Score)]": True,
            "Name contains the word 'day'": True, "Name contains the word 'da'": False, "Name starts with the word 'bo'": True, "Name starts with the word 'day'": False, "Name ends with the words 'bo day'": True, "Name does not contain the word 'o'": True, "Name does not end with the word 'day'": False,
            "Score > (2 * [AVERAGE(Score)])": False, "(Score - 5) >= 2": True, "abs((5 - Score)) = 2": True, "2019 > 2017": False, "2019 < 2017": True, "Men's size = 9 and Score = 7": True, "Name = \"Bo's\"": False,
            "month(Start) = 2": True, "weekday(Start) = 6": True, "days from Start to 2024-03-01 = 20": True, "year of Start = 2024": True, "Name contains 'or' and Score = 7": False, "Name = 'x or y'": False, "Score = 7 (the sheet's total and heading lines left out)": None,
            "Score = 8 (the sheet's total and heading lines left out)": False, "Region = 'North'": None, "Score > [MAX(Score)]": None, "(Bonus + Score) > 5": True, "((Bonus * Score) + Score) > 5": None, "at most 1 of Score > 5 and Bonus > 5": True, "at most 1 of Score > 5, Score < 9 and Bonus > 5": False, "row position > 3": None, "2018 > 2017": None, "Start = End": False,
            "(Region = 'North' or Score > 5)": True, "(Region = 'North' or Score > 8)": None}.items():
        assert _conditions("where " + label) is not None and _meets(_conditions("where " + label), row, headers) is right, (label, _conditions("where " + label) and _meets(_conditions("where " + label), row, headers), right)
    assert _meets(_conditions("where Start < End"), [*row[:3], "2024-02-10", *row[4:]], headers) is None, "a day alone beside a moment of it: which came first no cell says"
    assert _meets(_conditions("where Start < End"), [*row[:3], "2024-02-10", "2024-02-10", *row[5:]], headers) is False, "two days alike, as the sheet shows them"
    for unread in ("where Name sounds like 'bo'", "where (Score > 5", "where", "where the line is a record of the sheet, not a total or heading line"):
        assert _conditions(unread) is None, unread
    heads = tuple(head for _chip, head in headers)
    assert _works("Score - [AVERAGE(Score)]", heads)(row) == Decimal("1.4") and _works("(Score * 2) / 2017", heads)(row) == Decimal("1.75") and _works("Bonus * Score", heads)(row) is None, "a blank times a number is blank"
    assert _works("Score + Bonus", heads)(row) == 7 and _works("(Bonus * Score) + Score", heads)(row) is UNKNOWN, "a blank added counts 0, one worked out no sheet tells"
    assert _works("2018 - 2016", heads) is None and _formula("2018 - 2016", heads)(row) == 2 and _works("2019 - 2017", heads)(row) == -5, "figures alone name no column of the sheet"

    catalog, uploads, cases = _census()
    programs = dict(cases)
    line_of = {row[0]: row for row in uploads[0]["rows"]}

    def keep(name, place=0):
        """A line of the events put where a kept line stood, as the sheet shows it with what stands beside it."""
        return lambda view: view["rows"].__setitem__(place, [*(cell or None for cell in (*line_of[name][:7], line_of[name][7][:10])), *view["rows"][place][8:]])

    def drop(view):
        view["rows"].pop()
        view["lines"] -= 1

    def write(place, cell):
        return lambda view: [row.__setitem__(place, cell) for row in view["rows"][:None if place == -1 and view["op"] == "cross" else 1]]
    damages = [("count where compare columns", "filter", 0, keep("Di"), "does not meet 'Score > Bonus'"), ("count where compare columns", "filter", 0, drop, "leaves out ['Cy'"), ("count where either", "filter", 0, keep("Di"), "does not meet"),
               ("count where outside", "filter", 0, drop, "leaves out ['Di'"), ("count where contains", "filter", 0, keep("Ann"), "does not meet \"Name contains 'o'\""), ("count where in period", "filter", 0, keep("Ann"), "does not meet 'Day >= 2024-02-01'"),
               ("list with exactly one of the two above 1", "filter", 0, keep("Ann"), "does not meet 'exactly 1 of Score > 1 and Bonus > 1'"), ("count where above its average", "cross", 0, write(-1, "6.5"), "[Decimal('6.5')] is no line of"),
               ("count where above its average", "filter", 0, keep("Bob"), "does not meet 'Score > [AVERAGE(Score)]'"), ("total size", "convert", 1, write(-1, 99), "'abs([SUM(Bonus - Score)])' reads 99"), ("score as a share of the two in 2024", "convert", 0, write(-1, 99), "'Score + Bonus' reads 99"),
               ("top line by profit", "select", 0, write(-1, 5), "reads 5 where its line gives"), ("every name on a ticket", "anti_join", 0, drop, "no column of 'tickets' leaves these 4"),
               ("total to the nearest ten", "convert", 0, write(-1, 31), "'round([SUM(Score)], -1)' reads 31 where its line gives 28"), ("total to the nearest ten", "convert", 0, write(-1, 20), "reads 20 where its line gives 28"),
               ("total to the nearest ten", "convert", 0, write(-1, 28), "reads 28 where its line gives 28"), ("total to a whole number", "convert", 0, write(-1, 30), "'round([SUM(Score)])' reads 30 where its line gives 28"),
               ("average stated", "convert", 0, write(-1, 6), "'round([AVERAGE(Score)], 1)' reads 6 where its line gives 5.6"),
               ("count where in either of two ranges", "filter", 0, keep("Bo"), "does not meet"), ("count where in either of two ranges", "filter", 0, drop, "leaves out ['Di'"),
               ("count where closed after the day it opened", "filter", 0, lambda view: view["rows"].__setitem__(0, ["k4", "2024-09-20", "2024-09-15"]), "does not meet 'Closed > Opened'"),
               ("count where after bob's day", "filter", 1, keep("Ann"), "does not meet \"Day > [Day where Name = 'Bob']\""), ("count where after bob's day", "cross", 0, write(-1, "2024-01-01"), "is no line of 't_anchor_1_filtered'"),
               ("highest and lowest score", "cross", 0, write(-1, 8), "is no line of 't_anchor_1_total'"), ("highest and lowest score", "filter", 0, keep("Ann"), "does not meet 'Score = [MAX(Score)] or Score = [MIN(Score)]'"),
               ("names with the highest and the lowest total score", "filter", 0, drop, "leaves out ['Di'"), ("lines, total and average pay for each team", "group_agg", 0, write(2, 99), "SUM(Pay) reads 99"),
               ("lowest and highest score", "group_agg", 0, write(0, 9), "MIN(Score) reads 9"), ("first and last day", "group_agg", 0, write(1, "2025-03-01"), "MAX(Day) reads 2025-03-01"),
               ("lines below 5 in each of score and bonus", "convert", 0, write(2, 1), "'cell < 5' reads 1"), ("staff by range of pay in thousands", "convert", 0, write(-1, ">50"), "reads '>50' beside '31', which is in '30-50'"),
               ("count where line order", "filter", 1, keep("Ann"), "shows ['Ann'"), ("count where line order", "filter", 1, drop, "leaves out ['Bo'"), ("show after bob", "filter", 1, keep("Ann"), "shows ['Ann'"), ("show before bob", "filter", 1, keep("Cy"), "shows ['Cy'"),
               ("sum of first three", "filter", 0, keep("Di"), "shows ['Di'"), ("sum of first three", "filter", 0, drop, "leaves out ['Cy'"), ("count of last three above 5", "filter", 0, keep("Ann"), "shows ['Ann'"),
               ("count where in its earliest month", "group_agg", 0, write(0, "2024-02"), "MIN(month of Day) reads 2024-02"),
               ("score over bonus for each name", "sort", 0, lambda view: view["rows"].sort(key=lambda row: str(row[0])), "follows ['Bo', 6, 6, 1], against its order"), ("score over bonus for each name", "convert", 0, write(-1, 99), "'[SUM(Score)] / [SUM(Bonus)]' reads 99 where its line gives 3.5"),
               ("score over bonus in 2024", "filter", 0, keep("Di"), "does not meet 'Day <= 2024-12-31'"), ("score over bonus in 2024", "select", 0, write(-1, 9), "t_result: not 't_calculated''s lines"),
               ("name with the highest score over bonus", "topn", 0, lambda view: view["rows"].__setitem__(0, ["Ann", 3.5]), "not the lines its order puts first"),
               ("teams with the most different languages", "group_agg", 0, write(1, 9), "COUNT(DISTINCT Languages) reads 9"), ("teams with the most different languages", "topn", 0, drop, "leaves out ['Red'"),
               ("staff, different languages and lowest pay for each team", "group_agg", 0, write(2, 9), "COUNT(DISTINCT Languages) reads 9"), ("larger of score in millions and bonus in thousands", "group_agg", 1, write(0, 99), "SUM(Bonus) reads 99"),
               ("larger of score in millions and bonus in thousands", "convert", 0, write(-1, -1), "reads -1 where its line gives 1"), ("smaller of score in thousands and bonus in millions in 2024", "select", 0, write(-1, 1), "t_result: not 't_calculated''s lines"),
               ("count where bonus percent of score is above 0.1", "filter", 0, keep("Cy"), "does not meet '((Score * Bonus) / 100) > 0.1'"), ("count where bonus percent of score is above 0.1", "filter", 0, drop, "leaves out ['Bo'"),
               ("count where score less bonus is over half of score", "filter", 0, keep("Bo"), "does not meet '((Score - Bonus) / Score) > 0.5'"), ("count where score less bonus is over half of score", "filter", 0, drop, "leaves out ['Cy'"),
               ("count where score in thousands less bonus is below 5000", "filter", 0, keep("Ann"), "does not meet '((Score * 1000) - Bonus) < 5000'"), ("count where score in thousands less bonus is below 5000", "filter", 0, drop, "leaves out ['Di'")]
    for title, op, at, damage, because in damages:
        program = programs[title]
        record = _trail_record(catalog, program)
        served = {"views": record["views"], "deterministic": {"owed": owed(program, catalog), "kept_whole": record["kept_whole"]}}
        assert not (broken := _census_breaks(record["views"], served, uploads)), (title, broken)
        views = copy.deepcopy(record["views"])
        damage([view for view in views if view["op"] == op][at])
        broken = _census_breaks(views, {**served, "views": views}, uploads)
        assert any(because in line for line in broken), (title, op, because, broken)
    print(f"  PASS  the sheet contract holds every label and formula to the lines of its sheet, and refuses {len(damages)} sheets with one thing wrong")


def test_the_sheet_contract_reads_ranges_in_the_unit_their_question_states_them_in() -> None:
    """Ranges stated in percent over a column of fractions, in minutes over "4:55", in thousands over full figures, below
    zero, of hours over "8:15 AM", or with a gap between them were right on their sheets and refused by the contract, which
    read ranges of plain numbers alone, and 35 was "in '25-34'" of "25-34, 45-54" (2026-12-26). Each line's range stands
    beside its number, both as the column writes them, a column of times one way down the column, "1:10" of shifts an hour
    and ten minutes where that is what they write.
    Contrastive: a number between one range and the next as written is the lower one's still (17.5 of "12-17, 18-34").
    Negative: a number under another range, one in the gap given a range, a sheet headed by other ranges than it holds, and
    ranges that do not stand lowest first are refused."""
    from engine.program.decoder import DEFAULT_WEIGHTS, Decoder, _Search
    from engine.program.index import index_of
    from engine.program.language import Breakdown, Col
    from engine.program.names import COUNT
    from engine.program.scoring import Reading
    from engine.program.semantics import band_labels, bands_named
    from engine.program.words import WrittenNumbers, ranges_read
    from engine.sheet.names import IN_HOURS

    sheets = {  # the column, the question's ranges, the unit the units call reads of them, each line's range
        "percent": (["Margin", "6%", "14%", "10%", "41%", "20.5%"], "under 10%, 10-20% and over 20%", "", ["<10%", "10%-20%", "10%-20%", ">20%", ">20%"]),
        "out of one": (["Margin", "0.06", "0.14", "0.1", "0.41", "0.205"], "under 10%, 10-20%, 20-30% and 30%+", "", ["<10%", "10%-20%", "10%-20%", "30%+", "20%-30%"]),
        "minutes": (["Length", "0:48", "2:00", "4:55", "5:00", "14:12", "11:41"], "under 2, 2-5, 5-10 and over 10", "minutes", ["<0:02:00", "0:02:00-0:05:00", "0:02:00-0:05:00", "0:02:00-0:05:00", ">0:10:00", ">0:10:00"]),
        "hours": (["Time", "0:48:10", "2:00:00", "4:55:30", "5:00:00", "1:12:09"], "under 1, 1-3 and 3-5", "hours", ["<1:00:00", "1:00:00-3:00:00", "3:00:00-5:00:00", "3:00:00-5:00:00", "1:00:00-3:00:00"]),
        "thousands": (["Salary ($k)", "42", "50", "47.5", "75", "96"], "under 50k, 50k-75k and over 75k", "", ["<50", "50-75", "<50", "50-75", ">75"], "", 3),
        "in full": (["Salary", "42000", "50000", "47500", "75000", "96000"], "30k-50k, 50k-75k and over 75k", "", ["30000-50000", "30000-50000", "30000-50000", "50000-75000", ">75000"]),
        "below zero": (["Temperature", "-11", "-5", "0", "4", "-20"], "-20 to -10, -10 to 0 and 0-10", "", ["-20 to -10", "-10 to 0", "-10 to 0", "0-10", "-20 to -10"]),
        "numbers alone": (["Bathrooms", "0", "1", "2", "5", "3", "1.5"], "0, 1-2, 3-4 or 5+ bathrooms", "", ["0", "1-2", "1-2", "5+", "3-4", "1-2"]),
        "a gap": (["Age", "25", "34", "35", "44", "45", "54"], "25-34 and 45-54", "", ["25-34", "25-34", None, None, "45-54", "45-54"]),
        "the next number": (["Age", "12", "17.5", "18", "44", "55", "54.5"], "12-17, 18-34, 35-54 and 55+", "", ["12-17", "12-17", "18-34", "35-54", "55+", "35-54"]),
        "shifts in minutes": (["Worked", "0:20", "0:45", "1:10", "2:05", "0:30"], "under 30, 30-60 and over 60", "minutes", ["<0:30", "0:30-1:00", ">1:00", ">1:00", "0:30-1:00"], IN_HOURS),
        "shifts in hours": (["Worked", "0:20", "1:45", "2:10", "30:05", "2:00"], "under 1, 1-2 and over 2", "", ["<1:00", "1:00-2:00", ">2:00", ">2:00", "1:00-2:00"], IN_HOURS),
        "times of day": (["Start", "8:15 AM", "9:00 AM", "12:20 AM", "12:00 PM", "5:45 PM"], "before 9, 9-12 and after 12", "", ["<9:00", "9:00-12:00", "<9:00", "9:00-12:00", ">12:00"])}
    for title, ((head, *cells), question, unit, right, *read) in sheets.items():
        catalog, upload = _sheet_of("sheet", [["Item", head], *([f"item {at}", cell] for at, cell in enumerate(cells))], *read[:1])
        table = catalog.tables[0]
        table.units = {1: read[1]} if read[1:] else {}
        stated = ranges_read(WrittenNumbers(question).plain())[0].name.removeprefix("bands:") + (f" {unit}" if unit else "")
        grain = _Search(Decoder(catalog), Reading({f"bands:{stated}": 3.0}, question), DEFAULT_WEIGHTS, True, True).ranges_on(table, index_of(table), 1, stated)
        ranges = band_labels(bands_named(grain.partition(":")[2].partition("=")[0]))
        program = Breakdown(COUNT, None, "t0", (Col("t0", 1),), grain=grain)
        broken, views, checked = _told_of(catalog, program, [upload])
        assert not broken and checked.get("groups beside their values") == 1, (title, broken, checked)
        assert views[0]["op"] == "convert" and [row[-1] for row in views[0]["rows"]] == right, (title, views[0]["rows"], right)
        assert views[-1]["op"] == "sort" and [row[0] for row in views[-1]["rows"]] == [band for band in ranges if band in right], (title, views[-1]["rows"])
        other = next(band for band in ranges if band != right[2])
        broken = _told_of(catalog, program, [upload], lambda views: views[0]["rows"][2].__setitem__(-1, other))[0]      # noqa: B023
        assert any(f"reads {other!r} beside" in line for line in broken), (title, other, broken)
        said = views[0]["column_provenance"][-1]["column"]
        fewer = said.rsplit(", ", 1)[0] + ")"

        def headed(views):
            """Every sheet that shows the ranges headed by one range fewer."""
            for view in views:
                view["columns"] = [column.replace(said, fewer) for column in view["columns"]]      # noqa: B023
                view["label"] = (view["label"] or "").replace(said, fewer)      # noqa: B023
                for badge in view.get("column_provenance") or ():
                    badge["column"] = badge.get("column", "").replace(said, fewer)      # noqa: B023
        if ranges[-1] in right:
            broken = _told_of(catalog, program, [upload], headed)[0]
            assert any("beside" in line and "which is in" in line for line in broken), (title, fewer, broken)
        if len(views[-1]["rows"]) > 2:     # lowest first, by the numbers: a length of 2:00 before one of 11:41
            broken = _told_of(catalog, program, [upload], lambda views: views[-1]["rows"].reverse())[0]
            assert any("against its order" in line for line in broken), (title, broken)
    print(f"  PASS  the sheet contract reads ranges in {len(sheets)} ways a question states them, and refuses a number under another")


def test_a_lines_average_is_recomputed_from_the_sheet_that_shows_it() -> None:
    """The average of a line's cells in several columns is one formula of its sheet, "average(Test 1, Test 2, Test 3, Test
    4)", the cells it is worked out from beside it, and the contract that recomputes an answer's sheets reads it by its own
    words: a blank is none of them. By hand: Ann's 80, 70, 90 and 60 average 75, Ben's 50 and 70 60, Dan's three 95, Eve's
    four 55, and Cat, who sat none, has none. As a figure of each line and of a class, a condition against a number, a goal
    and the average of them all (71.25), a ranking and a difference; a column whose name holds a comma is one of them.
    Contrastive: the average of the cells of several lines says so in its heading, no column added across. Negative:
    another average on the sheet, or a line kept that does not pass, is refused."""
    from engine.program.language import Across, Agg, AverageAcross, Breakdown, Col, CompareFigure, CompareOwn, Equals, Rank, RowArithmetic, Show
    from engine.program.names import AVG, COUNT, ENTITY_LINE, GT, HIGHEST, LT, MINUS
    from engine.program.output import answer_columns

    rows = [["Student", "Class", "Test 1", "Test 2, oral", "Test 3", "Test 4", "Goal"], ["Ann", "A", "80", "70", "90", "60", "74"], ["Ben", "A", "50", "", "70", "", "65"], ["Cat", "B", "", "", "", "", "50"],
            ["Dan", "B", "90", "95", "", "100", ""], ["Eve", "B", "40", "50", "60", "70", "55"]]
    catalog, upload = _sheet_of("Grades", rows)
    t = catalog.tables[0].id
    student, tests = Col(t, 0), tuple(Col(t, at) for at in range(2, 6))
    own = AverageAcross(tests)
    missed = RowArithmetic(own, MINUS, Col(t, 6), both=True)
    for program, held in ((Breakdown(AVG, own, t, (student,)), [["Ann", 75], ["Ben", 60], ["Dan", 95], ["Eve", 55]]),
                          (Breakdown(AVG, own, t, (Col(t, 1),)), [["A", 67.5], ["B", 75]]),
                          (Breakdown(AVG, missed, t, (student,)), [["Ann", 1], ["Ben", -5], ["Eve", 0]]),
                          (Show(t, (student,), (CompareFigure(own, GT, 60.0),), listing=True), [["Ann"], ["Dan"]]),
                          (Show(t, (student,), (CompareFigure(missed, LT, 0.0),), listing=True), [["Ben"]]),
                          (Show(t, (student,), (CompareOwn(own, GT, AVG),), listing=True), [["Ann"], ["Dan"]]),
                          (Rank(ENTITY_LINE, t, HIGHEST, (), own, (student,)), [["Dan", 95]]),
                          (Agg(COUNT, None, t, (CompareFigure(own, GT, 60.0),)), [[2]])):
        broken, views, checked = _told_of(catalog, program, [upload])
        assert not broken and views[-1]["rows"] == held and not any(what.startswith("not made") for what in checked), (program, broken, views[-1]["rows"], checked)
    formula = "average(Test 1, Test 2, oral, Test 3, Test 4)"
    each = Breakdown(AVG, own, t, (student,))
    _broken, views, checked = _told_of(catalog, each, [upload])
    assert views[1]["columns"][-1] == formula and checked["calculated columns"] == 1, (views[1]["columns"], checked)
    assert any(formula in line for line in _told_of(catalog, each, [upload], lambda views: views[1]["rows"][1].__setitem__(-1, 30))[0]), "the two cells over four"
    kept = Show(t, (student,), (CompareFigure(own, GT, 60.0),), listing=True)
    assert _told_of(catalog, kept, [upload], lambda views: views[0]["rows"].append(["Ben", "A", "50", None, "70", None, "65"]))[0], "60 is not above 60"
    of_cells = Agg(AVG, Across(tests), t, (Equals(student, "ben"),), cells=True)
    broken, views, _checked = _told_of(catalog, of_cells, [upload])
    assert not broken and views[-1]["rows"] == [[60]] and answer_columns(of_cells, catalog) == ("average cell in Test 1 to Test 4",), (broken, views[-1], answer_columns(of_cells, catalog))
    print("  PASS  a line's average is read back from its sheet, a blank none of its cells")


def test_the_sheet_contract_orders_lines_by_the_time_of_a_day() -> None:
    """"Which job started first" of three that started one morning ranks by the time after the day, and its sheet, right,
    was refused: read by the day the three stand level, and "leaves out ['j1', '2024-02-10']" (2026-12-26). Where the
    ordering shows a time, lines rank by it. A visit at "12:20 AM" is the day's first, and was refused for one of 11:30, first
    as texts are. So does a list of the moments themselves, each by its own ("MIN(Started)" beside "Started"), which had stood
    in the sheet's order within a day and was refused once it stood in theirs.
    Contrastive: a ranking by the day shows the day alone, and keeps all who share it; a list of days has each once. Negative:
    the second to start in the first one's place, or two of them kept, is refused, and so are a visit of 8:15 AM under "after
    10 am" and a list whose one day stands in the sheet's order again."""
    from engine.program.language import Agg, Col, Compare, DateOf, Rank, Show
    from engine.program.names import COUNT, ENTITY_LINE, GT, HIGHEST, LOWEST

    catalog, upload = _sheet_of("jobs", [["Job", "Started"], ["j1", "2024-02-10 09:15"], ["j2", "2024-02-10 08:30"], ["j3", "2024-02-10 18:05"], ["j4", "2024-02-11 07:00"]])
    job, started = Col("t0", 0), Col("t0", 1)
    for direction, first in ((LOWEST, ["j2", "2024-02-10 08:30"]), (HIGHEST, ["j4", "2024-02-11 07:00"])):
        broken, views, _checked = _told_of(catalog, Rank(ENTITY_LINE, "t0", direction, (), DateOf(started, timed=True), (job,)), [upload])
        assert not broken and views[-1]["rows"] == [first], (direction, broken, views[-1]["rows"])
    timed, by_day = Rank(ENTITY_LINE, "t0", LOWEST, (), DateOf(started, timed=True), (job,)), Rank(ENTITY_LINE, "t0", LOWEST, (), DateOf(started), (job,))
    broken, views, checked = _told_of(catalog, by_day, [upload])
    assert not broken and [row[0] for row in views[-1]["rows"]] == ["j1", "j2", "j3"] and views[-1]["rows"][0][1] == "2024-02-10" and checked.get("top results recomputed"), (broken, views[-1]["rows"], checked)

    def both(views):
        views[-1]["rows"].append(["j1", "2024-02-10 09:15"])
        views[-1]["lines"] = 2
    for damage in (lambda views: views[-1]["rows"].__setitem__(0, ["j1", "2024-02-10 09:15"]), both):
        broken = _told_of(catalog, timed, [upload], damage)[0]
        assert any("not the lines its order puts first" in line for line in broken), broken
    of_a_day = ["j1", "j2", "j3"]     # as the sheet writes them: 09:15, 08:30, 18:05
    for order, jobs in ((HIGHEST, ["j4", "j3", "j1", "j2"]), (LOWEST, ["j2", "j1", "j3", "j4"])):
        moments, days = Show("t0", (started,), listing=True, order=order, timed=(started,)), Show("t0", (started,), listing=True, order=order)
        lines = Show("t0", (job, started), listing=True, every=True, order=order, by=started, timed=(started,))
        began = dict(upload["rows"])
        broken, views, checked = _told_of(catalog, moments, [upload])
        assert not broken and [row[0] for row in views[-1]["rows"]] == [began[name] for name in jobs] and checked.get("ordering, line after line"), (order, broken, views[-1]["rows"], checked)
        broken, views, checked = _told_of(catalog, lines, [upload])
        assert not broken and views[-1]["rows"] == [[name, began[name]] for name in jobs] and checked.get("ordering, line after line"), (order, broken, views[-1]["rows"], checked)
        broken, views, _checked = _told_of(catalog, days, [upload])
        assert not broken and [row[0] for row in views[-1]["rows"]] == sorted({began[name][:10] for name in jobs}, reverse=order == HIGHEST), (order, broken, views[-1]["rows"])
        as_written = ["j4", *of_a_day] if order == HIGHEST else [*of_a_day, "j4"]
        for program, rows in ((moments, [[began[name]] for name in as_written]), (lines, [[name, began[name]] for name in as_written])):
            broken = _told_of(catalog, program, [upload], lambda views: views[-1].__setitem__("rows", rows))[0]      # noqa: B023
            assert any("against its order" in line for line in broken), (order, broken)
    catalog, upload = _sheet_of("visits", [["Visit", "Start"], ["v1", "8:15 AM"], ["v2", "12:20 AM"], ["v3", "11:30 AM"], ["v4", "5:45 PM"]])
    visit, start = Col("t0", 0), Col("t0", 1)
    for direction, right, wrong in ((LOWEST, ["v2", "12:20 AM"], ["v3", "11:30 AM"]), (HIGHEST, ["v4", "5:45 PM"], ["v1", "8:15 AM"])):
        program = Rank(ENTITY_LINE, "t0", direction, (), start, (visit,))
        broken, views, _checked = _told_of(catalog, program, [upload])
        assert not broken and views[-1]["rows"] == [right], (direction, broken, views[-1]["rows"])
        broken = _told_of(catalog, program, [upload], lambda views: views[-1]["rows"].__setitem__(0, wrong))[0]      # noqa: B023
        assert any("not the lines its order puts first" in line for line in broken), (direction, broken)
    after = Agg(COUNT, None, "t0", (Compare(start, GT, 10.0),))
    broken, views, checked = _told_of(catalog, after, [upload])
    assert not broken and views[0]["label"] == "where Start > 10:00 AM" and [row[0] for row in views[0]["rows"]] == ["v3", "v4"] and not any(key.startswith("not made") for key in checked), (broken, views[0], checked)
    broken = _told_of(catalog, after, [upload], lambda views: views[0]["rows"].__setitem__(0, ["v1", "8:15 AM"]))[0]
    assert any("does not meet 'Start > 10:00 AM'" in line for line in broken), broken
    print("  PASS  the sheet contract orders lines by the time of a day where the sheet shows it, before noon and after")


def test_the_sheet_contract_tells_two_moments_of_one_day_apart() -> None:
    """A list of the times a form was sent holds 21:49 and 8:15 of one day, each a line of its own, and its sheets, right,
    were refused: a list stands in the order of each one's first line, found by its day alone, so "2021-07-19 21:49 follows
    2021-07-20 09:02, against its order" (2026-12-26). And what was wrong passed: read by its day, the answer's 21:49
    written 8:15 was the same line. Where both sheets show times, a line is its moment.
    Contrastive: a list of days has one line a day, and a cell that writes a day alone among timed ones is that day.
    Negative: the two moments merged into one, a time dropped from a kept line, from the list or from the answer, and one
    moment written for the other are refused, whichever way round the log writes its days, and so where every day reads
    either way round and only the sheet says which."""
    from engine.program.language import Col, Equals, Show

    def merged(views):
        views[-2]["rows"].pop(0)
        views[-2]["lines"] -= 1

    def cut(at, place):
        return lambda views: views[at]["rows"][0].__setitem__(place, views[at]["rows"][0][place].split(" ")[0])

    def swapped(views):
        views[-1]["rows"][0] = list(views[-1]["rows"][1])
    for way, days in {"American": ("7/19/2021", "7/20/2021", "7/22/2021"), "German": ("19.07.2021", "20.07.2021", "22.07.2021"), "ISO": ("2021-07-19", "2021-07-20", "2021-07-22"), "either way round": ("7/9/2021", "7/10/2021", "7/12/2021")}.items():
        catalog, upload = _sheet_of("log", [["Name", "Sent at"], ["Ann", f"{days[0]} 21:49"], ["Bo", f"{days[1]} 09:02"], ["Ann", f"{days[0]} 08:15"], ["Cy", days[2]], ["Bo", f"{days[1]} 09:02"]])
        name, sent = Col("t0", 0), Col("t0", 1)
        times, hers = Show("t0", (sent,), listing=True, timed=(sent,)), Show("t0", (sent,), (Equals(name, "ann"),), listing=True, timed=(sent,))
        broken, views, _checked = _told_of(catalog, times, [upload])
        assert not broken and len(views[-1]["rows"]) == 4 and [str(row[0]).split(" ")[1:] for row in views[-1]["rows"]] == [["21:49"], ["09:02"], ["08:15"], []], (way, broken, views[-1]["rows"])
        broken, views, _checked = _told_of(catalog, Show("t0", (sent,), listing=True), [upload])
        assert not broken and len(views[-1]["rows"]) == 3, (way, broken, views[-1]["rows"])
        broken, views, _checked = _told_of(catalog, hers, [upload])
        assert not broken and [view["op"] for view in views] == ["filter", "group_agg", "sort"] and len(views[-1]["rows"]) == 2, (way, broken, views)
        for program, damage, said in ((times, merged, "3 lines where 'log' holds 4 groups"), (times, cut(-2, 0), "is no group of 'log'"), (times, cut(-1, 0), "not 't_total''s lines"), (hers, swapped, "not 't_total''s lines"),
                                      (hers, cut(0, 1), "is no group of 't_filtered'"), (hers, merged, "1 lines where 't_filtered' holds 2 groups")):
            broken = _told_of(catalog, program, [upload], damage)[0]
            assert any(said in line for line in broken), (way, said, broken)
        if way != "either way round":     # the kept line is held to the log as well
            broken = _told_of(catalog, hers, [upload], cut(0, 1))[0]
            assert any("where every such line of 'log' writes a time" in line for line in broken), (way, broken)
    print("  PASS  the sheet contract tells two moments of one day apart, however the log writes its days")


def test_the_sheet_contract_works_out_the_time_between_two_columns() -> None:
    """"How long did job j1 take", from 09:15 to 17:40, reads a column the engine works out of the sheet's two, "Ended −
    Started", and each of its sheets, right, was refused: no words of the two moments are "8:25" (2026-12-26). The contract
    works the length out of the two cells beside it, on its own: across midnight, across a leap day's month end, and of two
    times of day on to the next such time, by a clock of twelve hours where the sheet writes one.
    Negative: a wrong length, one given to a job that ended before it started or whose cell writes a day alone, and one left
    out are refused, and so is a total of other lengths than the lines beside it hold."""
    from engine.program.catalog import Catalog
    from engine.program.language import Agg, Col, Compare, Equals, Show
    from engine.program.names import AVG, COUNT, GT, MAX, SUM
    from engine.sheet import TimesRead, compile_workbook, workbook_from_json
    from engine.sheet.names import OF_DAY

    def between(name, rows, said=""):
        """The sheet's own column of lengths, "<third column> − <second>", as the closed question names its start; ``said`` what
        the two columns' times say, where they write no day."""
        tab = {"name": name, "rows": rows}
        catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [tab]}), times={name: {2: TimesRead(said), 3: TimesRead(said, since=2)}}))
        assert [column.name for column in catalog.tables[0].columns][-1] == f"{rows[0][2]} − {rows[0][1]}", catalog.tables[0].columns
        return catalog, catalog.tables[0].id, {"name": name, "columns": rows[0], "rows": rows[1:]}
    catalog, jobs, upload = between("jobs", [["Job", "Started", "Ended"], ["j1", "2024-02-10 09:15", "2024-02-10 17:40"], ["j2", "2024-02-10 08:30", "2024-02-10 08:05"], ["j3", "2024-02-10 18:05", "2024-02-11 02:00"],
                                             ["j4", "2024-02-29 22:30", "2024-03-01 01:45"], ["j5", "2024-02-12", "2024-02-12 10:00"]])
    job, length = Col(jobs, 0), Col(jobs, 3)
    of = lambda name: Show(jobs, (length,), (Equals(job, name),))     # noqa: E731
    write = lambda cell, line=0: lambda views: views[0]["rows"][line].__setitem__(-1, cell)     # noqa: E731
    for title, program, shown in (("j1", of("j1"), "8:25"), ("j2, ended first", of("j2"), ""), ("j3, over midnight", of("j3"), "7:55"), ("j4, over a leap day", of("j4"), "3:15"), ("j5, a day alone", of("j5"), ""),
                                  ("the longest", Agg(MAX, length, jobs), "8:25"), ("the average", Agg(AVG, length, jobs), "6:31:40"), ("the total", Agg(SUM, length, jobs), "19:35"), ("over 5 hours", Agg(COUNT, None, jobs, (Compare(length, GT, 5.0),)), 2)):
        broken, views, _checked = _told_of(catalog, program, [upload])
        assert not broken and views[-1]["rows"][0][-1] == shown, (title, broken, views[-1]["rows"])
    whole = Agg(SUM, length, jobs)
    assert [row[-1] for row in _told_of(catalog, whole, [upload])[1][0]["rows"]] == ["8:25", None, "7:55", "3:15", None]
    for title, program, damage, said in (("a wrong length", of("j1"), write("8:24"), "reads '8:24' from '2024-02-10 09:15' to '2024-02-10 17:40'"), ("a length before its start", of("j2"), write("23:35", 1), "reads '23:35' from '2024-02-10 08:30'"),
                                         ("a length of a day alone", of("j5"), write("10:00", 4), "reads '10:00' from '2024-02-12' to"), ("a length left out", whole, write(None, 2), "reads None from '2024-02-10 18:05' to '2024-02-11 02:00'"),
                                         ("another total", whole, lambda views: views[-1]["rows"][0].__setitem__(-1, "19:36"), "SUM(Ended − Started) reads 19:36")):
        broken = _told_of(catalog, program, [upload], damage)[0]
        assert any(said in line for line in broken), (title, broken)
    for title, rows, right in (("a night shift", [["Name", "In", "Out"], ["Ann", "08:00", "16:30"], ["Bo", "22:15", "06:00"], ["Cy", "9:30", "13:05"]], ["8:30", "7:45", "3:35"]),
                               ("a clock of twelve hours", [["Name", "In", "Out"], ["Ann", "8:00", "4:30"], ["Bo", "11:15", "2:00"], ["Cy", "9:30", "12:05"]], ["8:30", "2:45", "2:35"])):
        catalog, shifts, upload = between("shifts", rows, OF_DAY)
        worked = Agg(SUM, Col(shifts, 3), shifts)
        broken, views, _checked = _told_of(catalog, worked, [upload])
        assert not broken and [row[-1] for row in views[0]["rows"]] == right, (title, broken, views[0]["rows"])
        broken = _told_of(catalog, worked, [upload], write("14:45", 1))[0]
        assert any("'Out − In' reads '14:45'" in line for line in broken), (title, broken)
    print("  PASS  the sheet contract works out the time between two columns, and refuses another")


def test_the_sheets_of_an_answer_of_nothing_show_what_was_looked_at() -> None:
    """"What was sold to Cy after May", where nothing was, answers with no row, and its trail, right, was refused by the sheet
    contract: "0 lines where 't_filtered' holds 1 groups", for a total over no lines has no figure and stands on no line
    (2026-12-26). The sheet before an answer of nothing shows what was looked at and found empty, and the answer's own
    sheet may be empty only where all its step gives is blank.
    Contrastive: one line's blank cell, and a total or a difference over blank cells, is a line of the answer, under the
    sheet that holds the line; a count of no lines is 0.
    Negative: an answer's sheet emptied of a figure or of a line, a blank cell's line left out, a figure where there is
    none, and a sheet before the answer emptied of the line looked at are refused."""
    from engine.program.language import Agg, Calc, Check, Col, Compare, Equals, Rank, Show
    from engine.program.names import COUNT, ENTITY_LINE, GT, HIGHEST, MINUS, SUM, VERSUS

    catalog, upload = _sheet_of("orders", [["Order", "Customer", "Amount", "Shipped", "Note"], ["o1", "Ann", 120, "2024-01-03", "gift"], ["o2", "Bob", 45, "", ""], ["o3", "Ann", "", "2024-02-10", ""], ["o4", "Cy", 80, "2024-03-05", "late"]])
    order, customer, amount, shipped, note = (Col("t0", at) for at in range(5))
    of = lambda name: (Equals(order, name),)     # noqa: E731
    over = (Compare(amount, GT, 500),)
    total = lambda name: Agg(SUM, amount, "t0", of(name))     # noqa: E731
    o2, o3 = ["o2", "Bob", "45", None, None], ["o3", "Ann", None, "2024-02-10", None]
    nothing, kept = "answers of nothing", {}
    for title, program, looked, shown, emptied in (
            ("a blank cell", Show("t0", (shipped,), of("o2")), [o2], [[""]], 0), ("two blank cells", Show("t0", (shipped, note), of("o2")), [o2], [["", ""]], 0), ("no such order", Show("t0", (shipped,), of("o9")), [], [], 0),
            ("a list of nobody", Show("t0", (customer,), over, listing=True), [], [], 0), ("the top of no line", Rank(ENTITY_LINE, "t0", HIGHEST, over, amount, shown=(customer,)), [], [], 0),
            ("a total of no line", Agg(SUM, amount, "t0", over), [], [], 1), ("a total of a blank", total("o3"), [o3], [[""]], 0), ("a count of no line", Agg(COUNT, None, "t0", over), [], [[0]], 0),
            ("a difference with a blank", Calc(total("o2"), MINUS, total("o3")), [o2], [[""]], 0), ("a difference with nothing", Calc(total("o2"), MINUS, total("o9")), [o2], [], 1), ("a verdict on nothing", Check(VERSUS, total("o3"), op=GT, number=10.0), [o3], [], 1)):
        broken, views, checked = _told_of(catalog, program, [upload])
        assert not broken and checked.get(nothing, 0) == emptied, (title, broken, checked)
        assert views[0]["op"] == "filter" and views[0]["rows"] == looked and not views[0].get("is_output"), (title, views[0]["rows"])
        assert views[-1]["is_output"] and views[-1]["rows"] == shown, (title, views[-1]["rows"])
        kept[title] = program

    def emptied_of(at):
        def damage(views):
            views[at].update(rows=[], lines=0)
        return damage

    def given(cell):
        def damage(views):
            views[-1].update(rows=[[cell]], lines=1)
        return damage
    whole = Agg(SUM, amount, "t0")
    for title, program, damage, said in (("the total itself left out", whole, emptied_of(-1), "0 lines where 'orders' holds 1 groups"), ("a count of no line left out", kept["a count of no line"], emptied_of(-1), "0 lines where 't_filtered' holds 1 groups"),
                                         ("the blank cell's line left out", kept["a blank cell"], emptied_of(-1), "keeps 0 lines where its order keeps 1"), ("a figure over a blank", kept["a total of a blank"], given(45), "reads 45 where 't_filtered' gives None"),
                                         ("a difference with nothing given", kept["a difference with nothing"], given(45), "t_result: not 't_calculated''s lines"), ("the line looked at left out", kept["a total of a blank"], emptied_of(0), "leaves out ['o3'"),
                                         ("a figure left out before the answer", kept["a verdict on nothing"], emptied_of(1), "0 lines where 't_1_filtered' holds 1 groups")):
        broken = _told_of(catalog, program, [upload], damage)[0]
        assert any(said in line for line in broken), (title, broken)
    print(f"  PASS  the sheets of {len(kept)} answers of nothing or of a blank cell show what was looked at, and none may leave a figure out")


def test_the_sheet_contract_reads_numbers_and_days_as_their_column_writes_them() -> None:
    """The contract read a cell alone, so it took "$1,200.50", "1.234,50 €", "45 kg", "3rd" and "3/4/2025" for texts
    (2026-12-26): right sheets were refused, "9,99 €" standing after "1.234,50 €" and 30 July before 14 December as texts
    do, and no total of such a column was held to its cells, nor one of times: 28:16 of six lengths could read 38:16. A
    column's cells are read together now, as numbers of one unit or as days in one order.
    Contrastive: days that read either way round ("3/4/2025" with no 13th beside it) and days of no year, a season's from
    September to May, are not read, and no sheet over them is refused. Negative: the first line's place given to the last,
    a figure of a total changed, and a line above the average left out are refused of every column."""
    import re
    from collections import Counter

    from engine.program.language import Agg, Breakdown, Col, CompareOwn, Contains, DateOf, Rank
    from engine.program.names import AVG, COUNT, ENTITY_LINE, GT, HIGHEST, LOWEST, MAX, SUM
    from engine.sheet.names import OF_DAY
    from tests.test_datasets import _quantity

    item, region, value = (Col("t0", at) for at in range(3))
    where = ["North", "South", "North", "East", "South", "North"]
    told = lambda key: key.startswith("not made")     # noqa: E731

    def sheet_of(cells, times="", typed=None):
        return _sheet_of("sales", [["Item", "Region", "Value"], *([f"i{at}", where[at], cell] for at, cell in enumerate(cells))], times, typed)

    def of_another(program, catalog):
        """The last sheet's lines as another answer's last sheet shows its own."""
        rows = _response(catalog, program, _served_record(catalog, program))["views"][-1]["rows"]
        return lambda views: views[-1].update(rows=rows)

    def a_figure_changed(views):
        for view in views:
            view["rows"] = [[re.sub(r"\d", lambda digit: str(int(digit[0]) % 9 + 1), str(row[0]), count=1)] for row in view["rows"]]

    def a_line_left_out(views):
        kept = next(view for view in views if view["op"] == "filter")
        kept["rows"].pop(0)
        kept["lines"] -= 1
        views[-1]["rows"] = [[kept["lines"]]]
    by_line = lambda direction, by: Rank(ENTITY_LINE, "t0", direction, (), by, (item,))     # noqa: E731
    recomputed = Counter()
    for title, cells, times, first, last, total, above in (
            ("money", ["$1,200.50", "$80.00", "$45.25", "$1,010.00", "$9.99", "$350.00"], "", "i0", "i4", "2695.74", 2),
            ("below zero in brackets", ["$1,200", "($80)", "$45", "($1,010)", "$10", "$350"], "", "i0", "i3", "515", 2),
            ("percents", ["12%", "7.5%", "30%", "41%", "3%", "18%"], "", "i3", "i4", "1.115", 2),
            ("a decimal comma", ["1.234,50", "80,00", "45,25", "1.010,00", "9,99", "350,00"], "", "i0", "i4", "2729.74", 2),
            ("euros after", ["1.234,50 €", "80,00 €", "45,25 €", "1.010,00 €", "9,99 €", "350,00 €"], "", "i0", "i4", "2729.74", 2),
            ("a unit", ["12 kg", "8.5 kg", "45 kg", "10 kg", "9 kg", "35 kg"], "", "i2", "i1", "119.5", 2),
            ("places", ["3rd", "1st", "10th", "2nd", "21st", "4th"], "", "i4", "i1", "41", 2),
            ("a note's mark", ["5*", "12", "8", "3", "9*", "7"], "", "i1", "i3", "44", 3),
            ("none given", ["5", "n/a", "12", "-", "7", ""], "", "i2", "i0", "24", 1),
            ("lengths", ["4:55", "3:10", "12:01", "0:48", "5:00", "2:22"], "", "i2", "i3", "28:16", 3),
            ("hours of the day", ["8:15", "9:00", "00:20", "12:00", "17:45", "11:30"], OF_DAY, "i4", "i2", "58:50", 3)):
        catalog, upload = sheet_of(cells, times)
        for program, right, damage, refusal in (
                (by_line(HIGHEST, value), first, of_another(by_line(LOWEST, value), catalog), "not the lines its order puts first"),
                (by_line(LOWEST, value), last, of_another(by_line(HIGHEST, value), catalog), "not the lines its order puts first"),
                (Agg(SUM, value, "t0"), total, a_figure_changed, "SUM(Value) reads"), (Breakdown(SUM, value, "t0", (region,)), None, None, None),
                (Agg(COUNT, None, "t0", (CompareOwn(value, GT, AVG),)), above, a_line_left_out, "not the lines of")):
            broken, views, checked = _told_of(catalog, program, [upload])
            shown = views[-1]["rows"][0][0]
            unmade = [key for key in checked if told(key) and (title, key) != ("hours of the day", "not made: a filter's lines it cannot tell")]     # 9:00 beside an average of 9:48:20
            assert not broken and not unmade, (title, program, broken, unmade)
            assert right is None or (str(_quantity(shown)) == right if program == Agg(SUM, value, "t0") else shown == right), (title, program, shown, right)
            recomputed.update(checked)
            if damage is not None and not (title == "hours of the day" and damage is a_line_left_out):
                broken = _told_of(catalog, program, [upload], damage)[0]
                assert any(refusal in line for line in broken), (title, program, broken)
    written = {"Tue, Mar 4 2025": "2025-03-04", "Sun, Dec 14 2025": "2025-12-14", "Tue, Mar 25 2025": "2025-03-25", "Sun, Jun 1 2025": "2025-06-01", "Wed, Jul 30 2025": "2025-07-30", "Sun, Mar 9 2025": "2025-03-09"}
    months = {"Mar 2025": "2025-03", "Dec 2025": "2025-12", "Apr 2025": "2025-04", "Jun 2025": "2025-06", "Jul 2025": "2025-07", "Feb 2025": "2025-02"}
    for title, cells, typed, first, last in (
            ("the month first", ["3/4/2025", "12/14/2025", "3/25/2025", "6/1/2025", "7/30/2025", "3/9/2025"], None, "i1", "i0"),
            ("the day first", ["4.3.2025", "14.12.2025", "25.3.2025", "1.6.2025", "30.7.2025", "9.3.2025"], None, "i1", "i0"),
            ("after its weekday", list(written), written, "i1", "i0"), ("a month alone", list(months), months, "i1", "i5")):
        catalog, upload = sheet_of(cells, typed=typed)
        for direction, right, other in ((HIGHEST, first, LOWEST), (LOWEST, last, HIGHEST)):
            broken, views, checked = _told_of(catalog, by_line(direction, DateOf(value)), [upload])
            assert not broken and not any(map(told, checked)) and views[-1]["rows"][0][0] == right, (title, direction, broken, checked, views[-1]["rows"])
            broken = _told_of(catalog, by_line(direction, DateOf(value)), [upload], of_another(by_line(other, DateOf(value)), catalog))[0]
            assert any("not the lines its order puts first" in line for line in broken), (title, direction, broken)
        broken, _views, checked = _told_of(catalog, Breakdown(MAX, DateOf(value), "t0", (region,)), [upload])
        assert not broken and not any(map(told, checked)), (title, broken, checked)
    season = {"Sep 14": "--09-14", "Oct 5": "--10-05", "Nov 2": "--11-02", "Jan 11": "--01-11", "Mar 8": "--03-08", "May 30": "--05-30"}
    for title, cells, typed, first in (("either way round", ["3/4/2025", "5/6/2025", "7/8/2025", "1/2/2025", "9/10/2025", "2/3/2025"], None, "i4"), ("a season", list(season), season, "i5")):
        catalog, upload = sheet_of(cells, typed=typed)
        broken, views, checked = _told_of(catalog, by_line(HIGHEST, DateOf(value)), [upload])
        assert not broken and any(key.startswith("not made: an ordering") for key in checked) and views[-1]["rows"][0][0] == first, (title, broken, checked, views[-1]["rows"])
        broken, _views, checked = _told_of(catalog, Breakdown(MAX, DateOf(value), "t0", (region,)), [upload])
        assert not broken and checked.get("not made: a total of cells it does not read"), (title, broken, checked)
    catalog, upload = sheet_of(["axb", "1000 wool", "100% wool", "a_b", "x_", "plain"])     # words, two of them with a number before them
    held = Agg(COUNT, None, "t0", (Contains(value, "0 wool"),))
    broken, views, checked = _told_of(catalog, held, [upload])
    assert not broken and not any(map(told, checked)) and views[-1]["rows"] == [[1]], (broken, checked, views[-1]["rows"])
    assert any("not the lines of" in line for line in _told_of(catalog, held, [upload], a_line_left_out)[0]), "the line that holds the words left out"
    print(f"  PASS  the sheet contract reads numbers in 11 ways a column writes them and days in 4 ({recomputed['totals recomputed']} totals, {recomputed['top results recomputed']} rankings), and guesses at none")


def test_the_sheet_contract_reads_a_column_by_its_whole_name() -> None:
    """A label over a column whose own name holds an "and", an "or", a comma or a sign was not read, or read as two
    conditions (2026-12-26): of "where Terms and conditions > 4" no line was held to it, "none of these > 4" was taken for
    a line above 4 in nothing and its right sheet refused, and a total of "Score > 5" for the lines above 5. Real sheets
    head columns "Food and drink" and "Revenue, net".
    Contrastive: the words and the signs between two columns part a label still. Negative: a line the label leaves out put
    among those it keeps, and one it keeps left out, are refused under every name."""
    from engine.program.language import Agg, Breakdown, Col, Compare, CompareOwn, Equals, Rank
    from engine.program.names import AVG, COUNT, ENTITY_LINE, GT, HIGHEST, LT, SUM
    from tests.test_datasets import _conditions, _meets

    item, region, value = (Col("t0", at) for at in range(3))
    cells, where = ["5", "8", "3", "12", "7", "9"], ["North", "South", "North", "East", "South", "North"]

    def one_more(views):
        views[0]["rows"].append(["i2", "North", "3"])
        views[0]["lines"] += 1
        views[-1]["rows"] = [[views[0]["lines"]]]

    def one_less(views):
        views[0]["rows"].pop()
        views[0]["lines"] -= 1
        views[-1]["rows"] = [[views[0]["lines"]]]
    for head in ("Terms and conditions", "Dead or alive", "Revenue, net", "none of these", "at least 2 of us", "at most 2 of us", "Score > 5", "a = b", "where", "Men's"):
        catalog, upload = _sheet_of("sheet", [["Item", "Region", head], *([f"i{at}", where[at], cell] for at, cell in enumerate(cells))])
        both = Agg(COUNT, None, "t0", (Compare(value, GT, 4), Compare(value, LT, 9), Equals(region, "north")))
        above = Agg(COUNT, None, "t0", (Compare(value, GT, 4),))
        for program, right in ((above, [[5]]), (both, [[1]]), (Agg(COUNT, None, "t0", (CompareOwn(value, GT, AVG),)), [[3]]), (Agg(SUM, value, "t0"), [["44"]]),
                               (Rank(ENTITY_LINE, "t0", HIGHEST, (), value, (item,)), [["i3", "12"]]), (Rank(ENTITY_LINE, "t0", HIGHEST, (), value, (item,), ends=True), [["i3", "12"], ["i2", "3"]]),
                               (Breakdown(SUM, value, "t0", (region,)), [["North", "17"], ["South", "15"], ["East", "12"]])):
            broken, views, checked = _told_of(catalog, program, [upload])
            assert not broken and not any(key.startswith("not made") for key in checked) and [list(map(str, row)) for row in views[-1]["rows"]] == [list(map(str, row)) for row in right], (head, program, broken, checked, views[-1]["rows"])
        for damage in (one_more, one_less):
            broken = _told_of(catalog, above, [upload], damage)[0]
            assert any("not the lines of" in line for line in broken), (head, damage.__name__, broken)
    headers = [("t", head) for head in ("Food and drink", "Food", "drink", "Games")]
    row = ["5", "9", None, "3"]
    for label, right in (("where Food and drink > 4", True), ("where Food and drink > 4 and Games > 4", False), ("where Food > 4 and drink > 4", False), ("where Food > 4 or drink > 4", True),
                         ("where Food and drink = 5 or Games = 5", True), ("where none of Food and drink > 6 and Games > 6", True), ("where at least 2 of Food and drink > 4, Food > 4 and Games > 4", True)):
        assert _meets(_conditions(label, headers), row, headers) is right, (label, _conditions(label, headers))
    assert _conditions("where Food and drink > 4") is None, "without the sheet's headers it says two things, and the first is no condition"
    print("  PASS  the sheet contract reads a column by its whole name, the words that join conditions in it")


def test_the_sheet_contract_takes_one_name_typed_two_ways_for_one_group() -> None:
    """A breakdown of "Ann", "ann" and "ANN " counts three lines of one name, and its right sheet was refused: "group keys or
    multiplicities differ", and six different names where the answer said four (2026-12-26). People type a name in more
    than one way on most real sheets, and the engine groups its cells whatever their case and their spaces.
    Contrastive: a code written in digits is no number, so "007", "7" and "07" are three codes, and an accent tells two
    names apart. Negative: one name's lines parted into two groups, a count of names that takes "ann" for another, 7
    counted with 007, and a line of 007 kept under "Code = '7'" are refused."""
    from engine.program.language import Agg, Breakdown, Col, Equals, NotEquals, Rank
    from engine.program.names import COUNT, COUNT_DISTINCT, ENTITY_GROUP, HIGHEST, SUM

    lines = [["Ann", "007", 1], ["ann", "7", 2], ["ANN ", "07", 3], ["Bob  Lee", "12", 4], ["bob lee", "12", 5], ["Café", "3", 6], ["Cafe", "3", 7]]
    catalog, upload = _sheet_of("sheet", [["Name", "Code", "Score"], *lines])
    name, code, score = (Col("t0", at) for at in range(3))
    by_name, by_code, names, codes = Breakdown(COUNT, None, "t0", (name,)), Breakdown(COUNT, None, "t0", (code,)), Agg(COUNT_DISTINCT, name, "t0"), Agg(COUNT_DISTINCT, code, "t0")
    seven = Agg(COUNT, None, "t0", (Equals(code, "7"),))
    for program, right in ((by_name, [["Ann", 3], ["Bob Lee", 2], ["Café", 1], ["Cafe", 1]]), (Breakdown(SUM, score, "t0", (name,)), [["Ann", 6], ["Bob Lee", 9], ["Café", 6], ["Cafe", 7]]), (names, [[4]]),
                           (Rank(ENTITY_GROUP, "t0", HIGHEST, (), score, key=name, function=SUM), [["Bob Lee", 9]]), (Agg(COUNT, None, "t0", (Equals(name, "ann"),)), [[3]]), (Agg(COUNT, None, "t0", (NotEquals(name, "ann"),)), [[4]]),
                           (by_code, [["007", 1], ["7", 1], ["07", 1], ["12", 2], ["3", 2]]), (codes, [[5]]), (seven, [[1]]), (Agg(COUNT, None, "t0", (NotEquals(code, "007"),)), [[6]])):
        broken, views, checked = _told_of(catalog, program, [upload])
        assert not broken and not any(key.startswith("not made") for key in checked), (program, broken, checked)
        assert [list(map(str, row)) for row in views[-1]["rows"]] == [list(map(str, row)) for row in right], (program, views[-1]["rows"])

    def written(rows):
        def change(views):
            for view in views:
                if view["op"] != "filter":
                    view.update(rows=[list(row) for row in rows], lines=len(rows))
        return change

    def one_more_line(views):
        views[0]["rows"].insert(0, ["Ann", "007", "1"])
        views[0]["lines"] += 1
        written([[2]])(views)
    for title, program, damage, refusal in (
            ("one name parted", by_name, written([["Ann", 2], ["ann", 1], ["Bob Lee", 2], ["Café", 1], ["Cafe", 1]]), "group keys or multiplicities differ"),
            ("two names joined", by_name, written([["Ann", 3], ["Bob Lee", 2], ["Café", 2]]), "holds 4 groups"), ("ann another name", names, written([[5]]), "COUNT(DISTINCT Name) reads 5"),
            ("7 with 007", by_code, written([["007", 2], ["07", 1], ["12", 2], ["3", 2]]), "holds 5 groups"), ("one code", codes, written([[3]]), "COUNT(DISTINCT Code) reads 3"), ("007 under 7", seven, one_more_line, "does not meet \"Code = '7'\"")):
        broken = _told_of(catalog, program, [upload], damage)[0]
        assert any(refusal in line for line in broken), (title, broken)
    print("  PASS  the sheet contract takes one name typed two ways for one group, and a code in digits for no number")


def test_the_sheet_contract_reads_a_list_without_the_headings_over_its_lines() -> None:
    """A list with "North team" over two people and "South team" over two more has four lines, and every right count, list
    and filter of it was refused (2026-12-26): "number of lines reads 4 where 'people' gives 6", "leaves out ['North team',
    None, None]" of "where Name != 'Bob'", and its first two lines taken for a heading and Ann. Where the sheets do not
    follow from the lines as they lie, they are read again without the headings, all of an answer's sheets one way.
    Contrastive: a person with nothing beside her name is a line where she is the last of her team, and where no heading
    stands over the list; "Europe" over "North team" is a heading as that is. Negative: a line left out, a heading shown
    among the people, and one more counted than there are, are refused; and the last line of a sheet heads nothing, so a
    list without it is another list."""
    from engine.program.language import Agg, Breakdown, Col, Equals, IsBlank, NotEquals, Show, Taken
    from engine.program.names import AFTER, COUNT, COUNT_DISTINCT, FIRST, LAST, SUM
    from tests.test_datasets import _upload, sheet_contract

    header, ann, bob, cy, di, eve = ["Name", "Size", "Score"], ["Ann", 3, 7], ["Bob", 1, 4], ["Cy", 2, 9], ["Di", 5, 2], ["Eve", "", ""]
    north, south, europe = ([words, "", ""] for words in ("North team", "South team", "Europe"))
    name, score = Col("t0", 0), Col("t0", 2)
    lines, others = Agg(COUNT, None, "t0"), Agg(COUNT, None, "t0", (NotEquals(name, "bob"),))
    teams = [header, north, ann, bob, south, cy, di]
    for title, rows, bold, cases in (
            ("two teams", teams, (1, 4), ((lines, [[4]]), (others, [[3]]), (Agg(COUNT, None, "t0", (IsBlank(score),)), [[0]]), (Agg(COUNT_DISTINCT, name, "t0"), [[4]]),
                                          (Breakdown(COUNT, None, "t0", (name,)), [["Ann", 1], ["Bob", 1], ["Cy", 1], ["Di", 1]]), (Agg(SUM, score, "t0", taken=Taken(FIRST, 2)), [[11]]),
                                          (Agg(SUM, score, "t0", taken=Taken(LAST, 3)), [[15]]), (Show("t0", (name,), (Equals(name, "bob"),), step=AFTER), [["Cy"]]))),
            ("a heading over headings", [header, europe, north, ann, bob, south, cy, di], (1, 2, 5), ((lines, [[4]]), (others, [[3]]), (Agg(SUM, score, "t0", taken=Taken(FIRST, 2)), [[11]]))),
            ("nothing beside the last of a team", [header, north, ann, eve, south, cy, di], (1, 4), ((lines, [[4]]), (Agg(COUNT, None, "t0", (IsBlank(score),)), [[1]]), (Agg(SUM, score, "t0", taken=Taken(LAST, 3)), [[11]]))),
            ("no heading", [header, ann, eve, bob, cy, di], (), ((lines, [[5]]), (Agg(COUNT, None, "t0", (IsBlank(score),)), [[1]]), (Agg(SUM, score, "t0", taken=Taken(FIRST, 2)), [[7]])))):
        catalog, upload = _sheet_of("people", rows, bold=bold)
        for program, right in cases:
            broken, views, checked = _told_of(catalog, program, [upload])
            assert not broken and not any(key.startswith("not made") for key in checked), (title, program, broken, checked)
            assert [[str(cell) for cell in row] for row in views[-1]["rows"]] == [[str(cell) for cell in row] for row in right], (title, program, views[-1]["rows"])
    catalog, upload = _sheet_of("people", teams, bold=(1, 4))

    def kept(change):
        def damage(views):
            sheet = next(view for view in views if view["op"] == "filter")
            change(sheet["rows"])
            sheet["lines"] = len(sheet["rows"])
            views[-1]["rows"] = [[len(sheet["rows"])]]
        return damage

    def refused(program, damage):
        """What the contract says of a trail whose Result is changed with its sheets: the lines alone can refuse it."""
        response = _response(catalog, program, _served_record(catalog, program))
        damage(response["views"])
        response["result"]["rows"] = [list(row) for row in response["views"][-1]["rows"]]
        return sheet_contract(response, [upload])
    assert not refused(others, lambda views: None) and not refused(lines, lambda views: None)
    for title, program, damage in (("a line left out", others, kept(lambda rows: rows.pop())), ("a heading among the people", others, kept(lambda rows: rows.insert(0, north))),
                                   ("Bob kept", others, kept(lambda rows: rows.insert(1, ["Bob", "1", "4"]))), ("one more counted", lines, lambda views: views[-1].update(rows=[[5]]))):
        assert refused(program, damage), title
    table = {"name": "people", "columns": header, "rows": [europe, north, ann, eve, south, cy, eve]}
    assert [[row[0] for row in _upload(table, way)[1]] for way in range(3)] == [["Europe", "North team", "Ann", "Eve", "South team", "Cy", "Eve"], ["Europe", "Ann", "Eve", "Cy", "Eve"], ["Ann", "Cy", "Eve"]], "as it lies, without what stands right over a fuller line, and without any heading"
    print("  PASS  the sheet contract reads a list without the headings over its lines, all of an answer's sheets one way")


def test_the_sheet_contract_holds_a_filter_by_a_heading_to_the_lines_under_it() -> None:
    """"where section = 'north team'" over a list with "North team" over two people, and "where line label contains 'Ann'",
    named no column of the sheet, so the contract let any line stand under them (2026-12-26). A line is under the headings
    over it in the upload, up to the next one, or under those a sheet was laid out with beside its lines ("Heading 1"), and
    its own label begins with its first words.
    Contrastive: what an upload does not show is not told, nor refused: whether "Europe" over "North team" stands over the
    team that follows it too, a line of figures over others ("North 12 14 11" over "Basic"), and which lines stand directly
    under a heading ("New England" stands under "Northeast"). The header said again over the second team, and a note under
    the list, are no lines of it, though a name alone there is. Negative: a line of the other team shown, a line of the team
    left out, and a heading said to hold every line that holds half, are refused."""
    from engine.program.language import Agg, Col, Compare, Equals, InSection, OnLine, Show
    from engine.program.names import AFTER, COUNT, GT
    from tests.test_datasets import CHECKED, _upload, sheet_contract

    header, ann, bob, cy, di = ["Name", "Size", "Score"], ["Ann", 3, 7], ["Bob", 1, 4], ["Cy", 2, 9], ["Di", 5, 2]
    north, south, europe, own, note = ([words, "", ""] for words in ("North team", "South team", "Europe", "O'Hara's", "Source: the office's own count"))
    teams, lines = [header, north, ann, bob, south, cy, di], "not made: a filter's lines it cannot tell"

    def held(catalog, upload, conditions, right, untold=False, table="t0"):
        program = Agg(COUNT, None, table, conditions)
        broken, views, checked = _told_of(catalog, program, [upload])
        assert not broken and views[-1]["rows"] == [[right]] and (lines in checked) == untold, (conditions, broken, views[-1]["rows"], checked)
        return program

    def refused(program, damage):
        """What the contract says of a trail whose filter keeps other lines, its count with them, or whose record is changed."""
        response = _response(catalog, program, _served_record(catalog, program))
        damage(response)
        response["views"][-1]["rows"] = [[response["views"][0]["lines"]]] if len(response["views"]) > 1 else response["views"][-1]["rows"]
        response["result"]["rows"] = [list(row) for row in response["views"][-1]["rows"]]
        CHECKED.clear()
        return sheet_contract(response, [upload])

    def kept(*rows):
        return lambda response: response["views"][0].update(rows=[[str(cell) for cell in row] for row in rows], lines=len(rows))

    catalog, upload = _sheet_of("people", teams, bold=(1, 4))
    under = held(catalog, upload, (InSection("t0", "north team"),), 2)
    held(catalog, upload, (InSection("t0", "sou", partial=True),), 2)
    over = held(catalog, upload, (InSection("t0", "south team"), Compare(Col("t0", 2), GT, 5)), 1)
    line = held(catalog, upload, (OnLine("t0", "an"),), 1)
    every = held(catalog, upload, (InSection("t0", "team", partial=True),), 4)
    for title, program, damage in (("a line of the other team", under, kept(ann, bob, cy)), ("a line left out", under, kept(ann)), ("the other team's", over, kept(cy, ann)),
                                   ("none of them", over, kept()), ("another line's", line, kept(bob)), ("a line that has not its words", line, kept(ann, bob)),
                                   ("every line, of one team", every, lambda response: response["deterministic"]["kept_whole"][0].update(label="where section contains 'nor'"))):
        assert refused(program, damage) and not refused(program, lambda response: None), title
    for title, rows, bold, conditions, right, untold in (
            ("an apostrophe", [header, own, ann, bob, south, cy, di], (1, 4), (InSection("t0", "o'hara's"),), 2, False),
            ("a year", [header, [2019, "", ""], ann, bob, [2020, "", ""], cy, di], (1, 4), (InSection("t0", "2019"),), 2, False),
            ("a heading over headings", [header, europe, north, ann, bob, south, cy, di], (1, 2, 5), (InSection("t0", "north team"),), 2, False),
            ("whether Europe stands over the next team", [header, europe, north, ann, bob, south, cy, di], (1, 2, 5), (InSection("t0", "europe"),), 2, True),
            ("the header said again", [header, north, ann, bob, south, header, cy, di], (0, 1, 4, 5), (InSection("t0", "south team"),), 2, False),
            ("a note under the list", [*teams, note], (1, 4), (InSection("t0", "south team"),), 2, False)):
        catalog, upload = _sheet_of("people", rows, bold=bold)
        program = held(catalog, upload, conditions, right, untold)
        held(catalog, upload, (), 4)
        assert refused(program, kept(ann, cy)), title
    catalog, upload = _sheet_of("people", [header, north, ann, bob, south, ["Ann", 2, 9], di], bold=(1, 4))     # two of one name: the line after the one in the south
    broken, views, checked = _told_of(catalog, Show("t0", (Col("t0", 0),), (Equals(Col("t0", 0), "ann"), InSection("t0", "south team")), step=AFTER), [upload])
    assert not broken and lines not in checked and views[-1]["rows"] == [["Di"]], (broken, checked, views[-1]["rows"])
    regions = [["Region", "Buildings", "Floorspace"], ["Census region", "", ""], ["Northeast", 793, 15951], ["New England", 275, 3749], ["Middle Atlantic", 518, 12202], ["Midwest", 1719, 25932],
               ["East North Central", 1110, 17561], ["West North Central", 609, 8371], ["Climate zone", "", ""], ["Cold", 539, 7044], ["Hot", 600, 9000]]
    catalog, upload = _sheet_of("buildings", regions, bold=(1, 8))
    direct = held(catalog, upload, (InSection("t0", "census region", direct=True),), 2, True)
    held(catalog, upload, (InSection("t0", "northeast"),), 2, True)
    assert refused(direct, kept(regions[2], regions[9])), "a line under another heading stands directly under none of these"
    prepared, laid = _laid_out(OFFICES)
    for way in ("with headings", "main lines"):
        held(prepared.catalog, OFFICES, (InSection(laid[(way, "Offices")].id, "north"),), 2, True, laid[(way, "Offices")].id) if way == "with headings" else \
            held(prepared.catalog, OFFICES, (OnLine(laid[(way, "Offices")].id, "north"),), 1, False, laid[(way, "Offices")].id)
    table = {"name": "people", "columns": header}
    assert [len(_upload({**table, "rows": rows}, 2)[1]) for rows in ([ann, note], [ann, ["Eve", "", ""]], [ann, header, bob], [north, ann, ["* on leave", "", ""], note])] == [1, 2, 2, 1]
    print("  PASS  the sheet contract holds a filter by a heading, or by a line's own words, to the lines under them")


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
                                  ("score by weekday", ["day of the week of Day", "total Score"], [["Tuesday", 9], ["Friday", 7], ["Saturday", 12]]),
                                  ("the month of any year with the most events", ["calendar month of Day", "number of lines"], [["February", 2], ["March", 2]]),
                                  ("bob's day as its month", ["calendar month of Day"], [["February"]])):
        program = programs[title]
        record = _served_record(catalog, program)
        output = next(view for view in record["views"] if view.get("is_output"))
        assert output["columns"] == result and output["rows"] == figure, (title, output["columns"], output["rows"])
        assert sheet_contract(served(record, program), uploads) == [], (title, sheet_contract(served(record, program), uploads))
        for view in record["views"]:
            if view is not output and "weekday" not in title and "month" not in title:
                assert not set(heads(view)) & set(result), f"{title}: {view['name']} is headed {heads(view)}, the Result's own name"
        if "weekday" in title or "events" in title:     # its groups, as a week or a year reads
            grouped = next(view for view in record["views"] if view["op"] == "group_agg")
            assert [row[0] for row in grouped["rows"]] == (["January", "February", "March"] if "month" in title else ["Tuesday", "Friday", "Saturday"]), grouped["rows"]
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

    written = ["Customer", "City", "Amount", "Currency", "Fee"]
    lines = [["Ann", "Paris", "100", "EUR", "1"], ["Bob", "Lyon", "50", "EUR", "2"], ["Cy", "Tokyo", "2000", "JPY", "30"],
             ["Di", "Osaka", "3000", "JPY", "40"], ["Ed", "Atlantis", "10", "EUR", "5"]]
    banks = mapping_name("orders", "Customer", "bank", "qid")

    def record_of(program, catalog, missed):
        amounts = {Col("t0", position): "own" for position, name in enumerate(_names(catalog)) if name in ("Amount", "Fee")}
        return _currency_record("total amount in CAD", catalog, program, "CAD", amounts, missed)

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
                record = record_of(program, catalog, missed)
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
    assert record_of(france, catalog, missed)["status"] == "satisfied"
    print("  PASS  every column an answer leaves lines out of is counted, whatever its kind and order")


# ------------------------------------------------------------------------------------- a sheet laid out another way (SR22)
def _upload_of(tab, grid, **more):
    """An upload of one tab as a client sends it: the lines under its first, and its grid as it lies."""
    return {"name": tab, "columns": [str(cell) for cell in grid[0]], "rows": [[str(cell) for cell in row] for row in grid[1:]],
            "grid": {"name": tab, "rows": grid, **more}}


KINDS = _upload_of("Table 20", [["Kind", 2016, 2017, 2018, 2019], ["Public", 120, 150, 90, 210], ["Private", 80, 95, 130, 160], ["Fees", 10, 12, 9, 15]])
SITES = _upload_of("Table 21", [["Site", 2016, 2017, 2018, 2019], ["Harbour", 3, 4, 6, 5], ["Hill", 2, 2, 1, 4], ["Lake", 7, 5, 8, 9]])
OFFICES = _upload_of("Offices", [["Office", 2017, 2018, 2019], ["North", 12, 14, 11], ["Basic", 4, 5, 7], ["Applied", 8, 9, 4],
                                 ["South", 10, 9, 19], ["Basic", 7, 6, 8], ["Applied", 3, 3, 11],
                                 ["West", 9, 7, 10], ["Basic", 1, 2, 4], ["Applied", 8, 5, 6]], rowIndents=[[at, 2] for at in (2, 3, 5, 6, 8, 9)])
SHOPS = _upload_of("Shops", [["Shop", "Town", "Year", "Sales", "Visits"], ["Ann's", "Lund", 2021, 100, 40], ["Ann's", "Lund", 2022, 130, 35], ["Ann's", "Lund", 2023, 90, 50],
                             ["Bo's", "Umea", 2021, 70, 20], ["Bo's", "Umea", 2022, 60, 25], ["Bo's", "Umea", 2023, 95, 30],
                             ["Cy's", "Lund", 2021, 40, 10], ["Cy's", "Lund", 2022, 45, 12], ["Cy's", "Lund", 2023, 44, 11]])
VISITS = _upload_of("Visits", [["Shop", "Year", "Visits"], ["Ann's", 2021, 40], ["Ann's", 2022, 35], ["Ann's", 2023, 50], ["Bo's", 2021, 20], ["Bo's", 2022, 25],
                               ["Bo's", 2023, 30], ["Cy's", 2021, 10], ["Cy's", 2022, 12], ["Cy's", 2023, 11]])
CASES = _upload_of("Cases", [["Case", "Officers", "Days"], ["A-1", "Ann Lee; Bo Day", 5], ["A-2", "Bo Day", 3], ["A-3", "Cy Fox; Ann Lee", 14], ["A-4", "Di Orr; Bo Day; Cy Fox", 2]])
MATCHES = _upload_of("Matches", [["Match", "Scorers", "Crowd"], ["M1", "Day, Lee (2)", 500], ["M2", "Lee", 420], ["M3", "Fox (3), Day", 610], ["M4", "Orr", 380], ["M5", "Day (2), Fox", 455]])
SHARES = _upload_of("Shares", [["Country", "Men", "Men", "Men", "Women", "Women", "Women", "Children", "Children", "Children"], [None, "share", "from", "to", "share", "from", "to", "share", "from", "to"],
                               ["Norway", 40, 35, 45, 38, 33, 43, 22, 18, 27], ["Chile", 51, 44, 58, 47, 41, 54, 30, 25, 36], ["Ghana", 33, 28, 39, 35, 30, 41, 19, 15, 24]])
CLINICS = _upload_of("Clinics", [["Clinic", 2021, 2022, 2023], ["Ash", "21.9%", "33.3%", "12%"], ["Birch", "7.5%", "8.1%", "9%"], ["Cedar", "40%", "38.5%", "41.2%"]])
# headers of two levels: each group of columns under a merged cell, and the same columns under every one of them
HOMES = _upload_of("Homes", [["Answer", "Married", None, "Single", None], [None, "No kids", "Kids", "No kids", "Kids"], ["Rent", 212, 145, 388, 97], ["Own", 431, 520, 160, 71], ["Other", 57, 34, 86, 23]],
                   merges=[{"s": {"r": 0, "c": at}, "e": {"r": 0, "c": at + 1}} for at in (1, 3)])
CREWS = _upload_of("Crews", [["Answer", "Day crew", None, None, "Night crew", None, None, "Office", None, None], [None, *["Share", "Low", "High"] * 3], ["Trust", 54, 50, 58, 41, 35, 46, 66, 61, 70],
                             ["Safety", 71, 67, 75, 63, 60, 66, 88, 84, 93]], merges=[{"s": {"r": 0, "c": at}, "e": {"r": 0, "c": at + 2}} for at in (1, 4, 7)])


ROTA = _upload_of("Rota", [["Shift", "Hall", "Mon", "Tue", "Wed"], ["Early", "North", "Ann", "Bo", "Ann"], ["Late", "North", "Bo", "-", "Cy"], ["Night", "South", "-", "-", "-"],
                           ["Early", "South", "Cy", "Cy", "Bo"], ["Late", "South", "Di", None, "Ann"]])
DUTY = _upload_of("Duty", [["Time", "Day 1", "Day 1", "Day 2"], [None, "Desk", "Door", "Desk"], ["9:00", "Ann, Bo", "Cy", "Di"], ["12:00", "Cy, Ann", None, "Bo, Cy"], ["15:00", "Bo", "Ann, Cy", "Cy"], ["18:00", "Di", "Bo", "Ann"]])


def _laid_out(*uploads, peers=(), steps=None, more=None):
    """(the preparation of ``uploads``, {(way, a tab laid out): its table there}, by the upload's own tab where the way lays it
    out once); ``peers``: the headings of the columns the loading reads as of one sort; ``steps``: {a column's heading, or a
    question of the call on steps in time: the option it reads there, or that option's text}, none of any other; ``more``: a
    rule that answers every question else."""
    def rule(key, question, state):
        if key.startswith("step_") and steps is not None:
            said = steps.get(state["columns"][key.removeprefix("step_")]["heading"] if key.startswith("step_c") else key, "none")
            return {said if said in question["criteria"] else next(option for option, text in question["criteria"].items() if text == json.dumps(said)): 0.97}
        if set(question["criteria"]) == {"peer", "own"}:
            return {"peer" if state["columns"][key]["heading"] in peers else "own": 0.97}
        return more(key, question, state) if more is not None else {}

    def laid():
        _key, prepared = prepared_workbook(normalize_tables([dict(table) for table in uploads]))
        ways = list(prepared.arranged.values())      # by change they are laid out as a call of their own reads their steps
        for way in ways:
            prepared.catalog.hold(way.catalog)      # as a question that reads it does
        return prepared, {(way.way, name): table for way in ways for table in reversed(way.catalog.tables) for name in (table.tab, table.layout.tab)}
    _use_fake_reader()
    return _with_transport(FakeTransport(rule), laid)


def _ways():
    """One question a way of laying an upload out, and two whose figure is read across the columns of a line: what is asked, its
    upload and way, the rearranged sheet's label, headers and lines, written by hand from the upload's own rows, the
    reading's program from the table's id and its columns by name, the steps after the sheet, the conditions, the answer."""
    from engine.program import names as N
    from engine.program.language import Across, Agg, Check, Compare, Equals, Groups, OneOf, Rank, RowArithmetic, Show

    def line(table, direction, where, measure, *shown):
        return Rank(N.ENTITY_LINE, table, direction, where, measure, shown)

    change, percent = "figure: change from the year before", "figure: percent change from the year before"
    years = dict(upload=KINDS, way="by column", label="each column of Table 20 a line", heads=["Year", "Public", "Private", "Fees"],
                 lines=[["2016", "120", "80", "10"], ["2017", "150", "95", "12"], ["2018", "90", "130", "9"], ["2019", "210", "160", "15"]])
    steps = dict(upload=KINDS, way="by change", label="each figure of Table 20 less the one before it",
                 heads=["Kind", "Year", "figure", "figure, the year before", change, percent],
                 lines=[["Public", "2017", "150", "120", "30", "25%"], ["Public", "2018", "90", "150", "-60", "-40%"], ["Public", "2019", "210", "90", "120", "133.333%"],
                        ["Private", "2017", "95", "80", "15", "18.75%"], ["Private", "2018", "130", "95", "35", "36.8421%"], ["Private", "2019", "160", "130", "30", "23.0769%"],
                        ["Fees", "2017", "12", "10", "2", "20%"], ["Fees", "2018", "9", "12", "-3", "-25%"], ["Fees", "2019", "15", "9", "6", "66.6667%"]])
    return [
        dict(asked="which year did Private first come above 100", **years, steps=["filter", "topn"], conditions=1, answer=[["130", 2018]],
             program=lambda a, c: line(a, N.LOWEST, (Compare(c["Private"], N.GT, 100),), c["Year"], c["Private"])),
        # columns that stand in groups: each group of them a line, or each column, its group and what it is of beside its name
        dict(asked="which group had the highest share in Chile", upload=SHARES, way="by group", label="each group of columns of Shares a line",
             heads=["A", "Norway: share", "Norway: from", "Norway: to", "Chile: share", "Chile: from", "Chile: to", "Ghana: share", "Ghana: from", "Ghana: to"],
             lines=[["Men", "40", "35", "45", "51", "44", "58", "33", "28", "39"], ["Women", "38", "33", "43", "47", "41", "54", "35", "30", "41"], ["Children", "22", "18", "27", "30", "25", "36", "19", "15", "24"]],
             steps=["topn"], conditions=0, answer=[["Men", 51]], program=lambda a, c: line(a, N.HIGHEST, (), c["Chile: share"], c["A"])),
        dict(asked="which group had the lowest upper end in Ghana", upload=SHARES, way="by column", label="each column of Shares a line", heads=["A", "Heading 1", "Heading 2", "Norway", "Chile", "Ghana"],
             lines=[["Men share", "Men", "share", "40", "51", "33"], ["Men from", "Men", "from", "35", "44", "28"], ["Men to", "Men", "to", "45", "58", "39"],
                    ["Women share", "Women", "share", "38", "47", "35"], ["Women from", "Women", "from", "33", "41", "30"], ["Women to", "Women", "to", "43", "54", "41"],
                    ["Children share", "Children", "share", "22", "30", "19"], ["Children from", "Children", "from", "18", "25", "15"], ["Children to", "Children", "to", "27", "36", "24"]],
             steps=["filter", "topn"], conditions=1, answer=[["Children", 24]], program=lambda a, c: line(a, N.LOWEST, (Equals(c["Heading 2"], "to"),), c["Ghana"], c["Heading 1"])),
        dict(asked="which office had the most Applied in 2019", upload=OFFICES, way="by heading", label="each heading of Offices a line",
             heads=["Office", "2017", "2018", "2019", "Basic: 2017", "Basic: 2018", "Basic: 2019", "Applied: 2017", "Applied: 2018", "Applied: 2019"],
             lines=[["North", "12", "14", "11", "4", "5", "7", "8", "9", "4"], ["South", "10", "9", "19", "7", "6", "8", "3", "3", "11"],
                    ["West", "9", "7", "10", "1", "2", "4", "8", "5", "6"]], steps=["topn"], conditions=0, answer=[["South", 11]],
             program=lambda a, c: line(a, N.HIGHEST, (), c["Applied: 2019"], c["Office"])),
        dict(asked="Applied of all offices in 2018", upload=OFFICES, way="with headings", label="the headings of Offices beside their lines",
             heads=["Heading 1", "Office", "2017", "2018", "2019"],
             lines=[[None, "North", "12", "14", "11"], ["North", "Basic", "4", "5", "7"], ["North", "Applied", "8", "9", "4"],
                    [None, "South", "10", "9", "19"], ["South", "Basic", "7", "6", "8"], ["South", "Applied", "3", "3", "11"],
                    [None, "West", "9", "7", "10"], ["West", "Basic", "1", "2", "4"], ["West", "Applied", "8", "5", "6"]], steps=["filter", "group_agg"], conditions=1, answer=[[17]],
             program=lambda a, c: Agg(N.SUM, c["2018"], a, (Equals(c["Office"], "applied"),))),
        dict(asked="which office had the most in 2019", upload=OFFICES, way="main lines", label="only the main lines of Offices", heads=["Office", "2017", "2018", "2019"],
             lines=[["North", "12", "14", "11"], ["South", "10", "9", "19"], ["West", "9", "7", "10"]], steps=["topn"], conditions=0, answer=[["South", 19]],
             program=lambda a, c: line(a, N.HIGHEST, (), c["2019"], c["Office"])),
        dict(asked="which shop's sales rose most from 2021 to 2023", upload=SHOPS, way="by period", label="each period of Shops a column",
             heads=["Shop", "Town", "Sales 2021", "Sales 2022", "Sales 2023", "Visits 2021", "Visits 2022", "Visits 2023"],
             lines=[["Ann's", "Lund", "100", "130", "90", "40", "35", "50"], ["Bo's", "Umea", "70", "60", "95", "20", "25", "30"],
                    ["Cy's", "Lund", "40", "45", "44", "10", "12", "11"]], steps=["select", "topn"], conditions=0, answer=[["Bo's", 25]],
             program=lambda a, c: line(a, N.HIGHEST, (), RowArithmetic(c["Sales 2023"], "-", c["Sales 2021"]), c["Shop"])),
        # one figure: its cells stand under the periods alone, so the label names it
        dict(asked="which shop had the most visits in 2022", upload=VISITS, way="by period", label="each period of Visits a column of Visits", heads=["Shop", "2021", "2022", "2023"],
             lines=[["Ann's", "40", "35", "50"], ["Bo's", "20", "25", "30"], ["Cy's", "10", "12", "11"]], steps=["topn"], conditions=0, answer=[["Ann's", 35]],
             program=lambda a, c: line(a, N.HIGHEST, (), c["2022"], c["Shop"])),
        dict(asked="which year saw the biggest drop in Public", **steps, steps=["filter", "topn"], conditions=1, answer=[["2018", -60]],
             program=lambda a, c: line(a, N.LOWEST, (Equals(c["Kind"], "public"),), c[change], c["Year"])),
        dict(asked="which kind rose by the highest percent, and when", **steps, steps=["topn"], conditions=0, answer=[["Public", "2019", "133.333%"]],
             program=lambda a, c: line(a, N.HIGHEST, (), c[percent], c["Kind"], c["Year"])),
        # the main lines laid out again by change: a yes or a no over them
        dict(asked="did North rise every year", upload=OFFICES, way="main lines by change", label="each figure of the main lines of Offices less the one before it",
             heads=["Office", "Year", "figure", "figure, the year before", change, percent],
             lines=[["North", "2018", "14", "12", "2", "16.6667%"], ["North", "2019", "11", "14", "-3", "-21.4286%"], ["South", "2018", "9", "10", "-1", "-10%"],
                    ["South", "2019", "19", "9", "10", "111.111%"], ["West", "2018", "7", "9", "-2", "-22.2222%"], ["West", "2019", "10", "7", "3", "42.8571%"]],
             steps=["filter", "group_agg", "filter", "group_agg", "cross", "convert", "select"], conditions=2, answer=[["No"]],
             program=lambda a, c: Check(N.EVERY, Agg(N.COUNT, None, a, (Equals(c["Office"], "north"), Compare(c[change], N.GT, 0))),
                                        right=Agg(N.COUNT, None, a, (Equals(c["Office"], "north"),)))),
        # the items a column's cells list, each a line; the number in its brackets beside it, 1 where a tally writes none
        dict(asked="how many days did Ann Lee's cases take", upload=CASES, way="by item", label="each item of Officers in Cases a line", heads=["Case", "Officers", "Days"],
             lines=[["A-1", "Ann Lee", "5"], ["A-1", "Bo Day", "5"], ["A-2", "Bo Day", "3"], ["A-3", "Cy Fox", "14"], ["A-3", "Ann Lee", "14"],
                    ["A-4", "Di Orr", "2"], ["A-4", "Bo Day", "2"], ["A-4", "Cy Fox", "2"]], steps=["filter", "group_agg"], conditions=1, answer=[[19]],
             program=lambda a, c: Agg(N.SUM, c["Days"], a, (Equals(c["Officers"], "ann lee"),))),
        dict(asked="how many goals did Lee score", upload=MATCHES, way="by item", label="each item of Scorers in Matches a line", heads=["Match", "Scorers", "Scorers: number in brackets", "Crowd"],
             lines=[["M1", "Day", "1", "500"], ["M1", "Lee", "2", "500"], ["M2", "Lee", "1", "420"], ["M3", "Fox", "3", "610"], ["M3", "Day", "1", "610"], ["M4", "Orr", "1", "380"],
                    ["M5", "Day", "2", "455"], ["M5", "Fox", "1", "455"]], steps=["filter", "group_agg"], conditions=1, answer=[[3]],
             program=lambda a, c: Agg(N.SUM, c["Scorers: number in brackets"], a, (Equals(c["Scorers"], "lee"),))),
        # each two items of one cell a line: who stands beside whom
        dict(asked="who has worked with Ann Lee", upload=CASES, way="by pair", label="each pair of items of Officers in Cases a line", heads=["Case", "Officers", "Other Officers", "Days"],
             lines=[["A-1", "Ann Lee", "Bo Day", "5"], ["A-1", "Bo Day", "Ann Lee", "5"], ["A-2", "Bo Day", None, "3"], ["A-3", "Cy Fox", "Ann Lee", "14"], ["A-3", "Ann Lee", "Cy Fox", "14"],
                    ["A-4", "Di Orr", "Bo Day", "2"], ["A-4", "Di Orr", "Cy Fox", "2"], ["A-4", "Bo Day", "Di Orr", "2"], ["A-4", "Bo Day", "Cy Fox", "2"], ["A-4", "Cy Fox", "Di Orr", "2"],
                    ["A-4", "Cy Fox", "Bo Day", "2"]], steps=["filter", "group_agg", "sort"], conditions=1, answer=[["Bo Day"], ["Cy Fox"]],
             program=lambda a, c: Show(a, (c["Other Officers"],), (Equals(c["Officers"], "ann lee"),), listing=True)),
        # a figure read across the columns of its lines: the cells beside their lines follow the rearranged sheet
        dict(asked="which of Public and Private was higher in 2016", **years, steps=["join", "filter", "group_agg", "topn"], conditions=1, answer=[["Public", 120]],
             program=lambda a, c: Rank(N.ENTITY_PEER, a, where=(Equals(c["Year"], 2016),), peers=(c["Public"].position, c["Private"].position))),
        dict(asked="the average of Public and Private over the years", **years, steps=["filter", "group_agg"], conditions=0, answer=[[129.375]],
             program=lambda a, c: Agg(N.AVG, Across((c["Public"], c["Private"])), a, cells=True)),
        # a header of two levels: each stands beside the names of the columns, and each group of columns is a line of its own
        dict(asked="which of the single rent most", upload=HOMES, way="by column", label="each column of Homes a line", heads=["A", "Heading 1", "Heading 2", "Rent", "Own", "Other"],
             lines=[["Married No kids", "Married", "No kids", "212", "431", "57"], ["Married Kids", "Married", "Kids", "145", "520", "34"], ["Single No kids", "Single", "No kids", "388", "160", "86"],
                    ["Single Kids", "Single", "Kids", "97", "71", "23"]], steps=["filter", "topn"], conditions=1, answer=[["No kids", 388]],
             program=lambda a, c: line(a, N.HIGHEST, (Equals(c["Heading 1"], "single"),), c["Rent"], c["Heading 2"])),
        dict(asked="whose lowest and highest trust lie furthest apart", upload=CREWS, way="by group", label="each group of columns of Crews a line",
             heads=["A", "Trust: Share", "Trust: Low", "Trust: High", "Safety: Share", "Safety: Low", "Safety: High"],
             lines=[["Day crew", "54", "50", "58", "71", "67", "75"], ["Night crew", "41", "35", "46", "63", "60", "66"], ["Office", "66", "61", "70", "88", "84", "93"]],
             steps=["select", "topn"], conditions=0, answer=[["Night crew", 11]],
             program=lambda a, c: line(a, N.HIGHEST, (), RowArithmetic(c["Trust: High"], "-", c["Trust: Low"]), c["A"])),
        # each cell a line (2026-12-25): a heading is one of the things asked about, and what stands under all of them is one list
        dict(asked="on which days does Ann work", upload=ROTA, peers=("Mon", "Tue", "Wed"), way="by cell", label="each cell of Rota a line", heads=["Shift", "Hall", "Column heading", "Cell"],
             lines=[["Early", "North", "Mon", "Ann"], ["Early", "North", "Tue", "Bo"], ["Early", "North", "Wed", "Ann"], ["Late", "North", "Mon", "Bo"], ["Late", "North", "Wed", "Cy"], ["Night", "South", None, None],
                    ["Early", "South", "Mon", "Cy"], ["Early", "South", "Tue", "Cy"], ["Early", "South", "Wed", "Bo"], ["Late", "South", "Mon", "Di"], ["Late", "South", "Wed", "Ann"]],
             steps=["filter", "group_agg", "sort"], conditions=1, answer=[["Mon"], ["Wed"]],
             program=lambda a, c: Show(a, (c["Column heading"],), (Equals(c["Cell"], "ann"),), listing="distinct")),
        dict(asked="who works in both halls", upload=ROTA, peers=("Mon", "Tue", "Wed"), way="by cell", label="each cell of Rota a line", heads=["Shift", "Hall", "Column heading", "Cell"],
             lines=[["Early", "North", "Mon", "Ann"], ["Early", "North", "Tue", "Bo"], ["Early", "North", "Wed", "Ann"], ["Late", "North", "Mon", "Bo"], ["Late", "North", "Wed", "Cy"], ["Night", "South", None, None],
                    ["Early", "South", "Mon", "Cy"], ["Early", "South", "Tue", "Cy"], ["Early", "South", "Wed", "Bo"], ["Late", "South", "Mon", "Di"], ["Late", "South", "Wed", "Ann"]],
             steps=["filter", "group_agg", "group_agg", "cross", "filter", "sort"], conditions=2, answer=[["Ann"], ["Bo"], ["Cy"]],
             program=lambda a, c: Groups(a, c["Cell"], N.KEPT_STANDS, (OneOf(c["Hall"], ("north", "south")),), c["Hall"], listing=True)),
        dict(asked="how many turns does Ann have at the desk", upload=DUTY, peers=("Day 1 / Desk", "Day 1 / Door", "Day 2 / Desk"), way="by item", label="each item of the cells of Duty a line", heads=["Time", "Column heading 1", "Column heading 2", "Cell"],
             lines=[["9:00", "Day 1", "Desk", "Ann"], ["9:00", "Day 1", "Desk", "Bo"], ["9:00", "Day 1", "Door", "Cy"], ["9:00", "Day 2", "Desk", "Di"], ["12:00", "Day 1", "Desk", "Cy"], ["12:00", "Day 1", "Desk", "Ann"],
                    ["12:00", "Day 2", "Desk", "Bo"], ["12:00", "Day 2", "Desk", "Cy"], ["15:00", "Day 1", "Desk", "Bo"], ["15:00", "Day 1", "Door", "Ann"], ["15:00", "Day 1", "Door", "Cy"], ["15:00", "Day 2", "Desk", "Cy"],
                    ["18:00", "Day 1", "Desk", "Di"], ["18:00", "Day 1", "Door", "Bo"], ["18:00", "Day 2", "Desk", "Ann"]],
             steps=["filter", "group_agg"], conditions=1, answer=[[3]],
             program=lambda a, c: Agg(N.COUNT, None, a, (Equals(c["Cell"], "ann"), Equals(c["Column heading 2"], "desk")))),
    ]


def _reading(case, prepared, laid):
    """The program of one of _ways' questions on the preparation of its upload."""
    from engine.program.language import Col

    table = laid[(case["way"], case["upload"]["name"])]
    return case["program"](table.id, {name: Col(table.id, at) for at, name in enumerate(_names(prepared.catalog, table.id))})


def _response(catalog, program, record):
    """A served answer as the dataset suite reads it: its sheets, its Result and what its run declares."""
    from engine.program.lowering import owed

    output = record["views"][-1]
    return {"views": record["views"], "result": {"columns": list(output["columns"]), "rows": [list(row) for row in output["rows"]]},
            "deterministic": {**record, "owed": owed(program, catalog)}}


def test_a_sheet_laid_out_another_way_is_the_trails_first_sheet() -> None:
    """"In which fiscal year did total clinical trials R&D expenditures first exceed 3 billion dollars?" (FD-0250, 2026-12-25)
    is answered over the sheet with each of its columns a line, and its first derived sheet read "Year" and "All clinical
    trials R&D", which stood on no sheet a person had seen. The table as the engine laid it out is the trail's first sheet,
    one label a way (engine/sheet/arranged.py SAID): its lines as written here by hand from the upload's rows, each cell badged
    as the upload's, a change as computed beside the two figures it is computed from, every later sheet reading it. Both
    emitters run it as a stage of its own (_trail_run raises where a stage's rows differ), the reading declares it (owed), and
    the dataset suite's contract holds it to the upload, on the run's record and on the served one."""
    from engine.deterministic import ExecutionMode
    from engine.sheet.arranged import BY_THING, SAID
    from tests.test_datasets import _rearranged
    from tests.test_datasets import _sheet as _shown

    assert {case["way"].split("main lines ")[-1] for case in _ways()} == set(SAID) - {BY_THING}, "a way of laying a sheet out has no trail here"     # several tabs' is test_several_tabs_are_gathered...'s
    for case in _ways():
        prepared, laid = _laid_out(case["upload"], peers=case.get("peers", ()))
        catalog, tab = prepared.catalog, case["upload"]["name"]
        program = _reading(case, prepared, laid)
        run, _tables_read = _trail_run(catalog, program)
        record, served = run.record(), _served_record(catalog, program)
        sheet = record["views"][0]
        heads, lines = _sheet(sheet)
        computed = {head: "change" if head.endswith("change from the year before") else "tally" for head in case["heads"] if head.endswith(("change from the year before", ": number in brackets"))}
        assert [view["op"] for view in record["views"]] == ["arrange", *case["steps"]], (case["asked"], [(view["op"], view["label"]) for view in record["views"]])
        assert (sheet["name"], sheet["logical_name"], sheet["label"], sheet["inputs"]) == ("t_rearranged", "rearranged", case["label"], [tab]), (case["asked"], sheet)
        assert heads == [("" if head in computed else tab, head) for head in case["heads"]], (case["asked"], heads)
        assert lines == case["lines"] and sheet["lines"] == len(lines), (case["asked"], lines)
        assert sheet["column_provenance"] == [
            {"kind": "derived", "source": "Prereasoner", "column": head, "operation": computed[head]} if head in computed
            else {"kind": "input", "source": "upload", "table": tab, "column": head} for head in case["heads"]], (case["asked"], sheet["column_provenance"])
        # the places on the sheet of an item and of what stands beside it, none any other way
        layout, listed = laid[(case["way"], tab)].layout, re.match("each (?:pair of )?items? of (?:the cells of |(.+) in )", case["label"])
        named = listed and (listed[1] or "Cell")
        own = [at for at, head in enumerate(case["heads"], 1) if listed and head in (named, f"Other {named}", f"{named}: number in brackets")]
        assert [at for at in (layout.item, layout.beside) if at] == own and (layout.item > 0) == (listed is not None), (case["asked"], layout.item, layout.beside)
        assert any("t_rearranged" in view["inputs"] for view in record["views"][1:]) and all(tab not in view["inputs"] for view in record["views"][1:]), \
            f"{case['asked']}: a later sheet reads the upload past its rearranged sheet"
        manifest = run.emission.python.manifest
        assert run.mode is ExecutionMode.VERIFY and manifest["view_operations"]["t_rearranged"] == "arrange" and sheet["sql"] and sheet["python"], case["asked"]
        for at in range(len(lines)) if case.get("peers") else ():        # by cell, a cell left out, or one line's beside another's, is refused
            if lines[at][-1] is not None:
                assert _rearranged(sheet, (_shown(sheet)[0], lines[:at] + lines[at + 1:], len(lines) - 1), case["upload"]), (case["asked"], "left out", lines[at])
            if at and lines[at][-1] != lines[at - 1][-1]:
                assert _rearranged(sheet, (_shown(sheet)[0], [*lines[:at - 1], [*lines[at - 1][:-1], lines[at][-1]], [*lines[at][:-1], lines[at - 1][-1]], *lines[at + 1:]], len(lines)), case["upload"]), (case["asked"], at)
        for shown in (record, served):
            response = _response(catalog, program, shown)
            assert response["deterministic"]["owed"] == {"stages": [], "combined": [], "arranged": [case["label"]], "filters": case["conditions"]}, (case["asked"], response["deterministic"]["owed"])
            assert not (broken := _census_breaks(response["views"], response, [case["upload"]])), (case["asked"], broken)
        assert served["views"][-1]["rows"] == case["answer"], (case["asked"], served["views"][-1]["rows"])
    print(f"  PASS  a sheet laid out another way is the trail's first sheet, in each of {len(SAID)} ways")


def test_a_sheet_of_the_changes_between_named_steps_is_held_to_its_upload() -> None:
    """The figures of a sheet by change run through quarters, seasons, weeks, months by name or matchdays, in a column listed
    either way or over the figures, a larger step beside the smaller (engine/sheet/arranged.py by_change, 2026-12-27). The
    contract knew changes from the year or the line before alone, in one column of periods. Here each such sheet, its
    lines worked out from the upload's own rows, stands on the trail and is held to the upload; a figure of another step, two
    lines' exchanged, another step's name and a step left out between two others are refused. Made-up rows."""
    from engine.program import names as N
    from engine.program.language import Agg
    from tests.test_datasets import _rearranged, _sheet

    held = (52, 61, 48, 70, 66, 59, 83, 77)
    quarters = [f"Q{at % 4 + 1} {2021 + at // 4}" for at in range(8)]
    months, seasons, years = ("Jan", "Feb", "Mar", "Apr"), ("2021-22", "2022-23", "2023-24"), (2021, 2022, 2023, 2024)
    points = {(season, day): 100 * at + 7 * day - (at * day) % 5 for at, season in enumerate(seasons) for day in (1, 2, 3, 4)}
    grid = {(year, month): 10 * (year - 2020) + (at * 7 + year) % 9 for year in years for at, month in enumerate(months)}
    shops = {"Leith": (14, 11, 17, 12), "Ayr": (6, 9, 5, 8), "Elgin": (21, 26, 24, 31)}
    down = [["Quarter", "Revenue"], *map(list, zip(quarters, held))]

    def stepped(*runs) -> list[tuple]:
        """[(whose and step, the figure, the one before it)] of each run of (step, figure)."""
        return [(names, now, was) for run in runs for (_names, was), (names, now) in zip(run, run[1:])]
    in_order = lambda figures: [(tuple(map(str, names)), figure) for names, figure in figures.items()]     # noqa: E731
    by_season = [in_order({name: figure for name, figure in points.items() if name[0] == season}) for season in seasons]
    cases = [
        # what is uploaded, what of it is read as steps, the tab, its own headings, its lines
        (down, {"Quarter": "early"}, "Sales by change", ["Quarter"], stepped([((name,), figure) for name, figure in zip(quarters, held)])),
        ([down[0], *down[:0:-1]], {"Quarter": "late"}, "Sales by change", ["Quarter"], stepped([((name,), figure) for name, figure in zip(quarters, held)])),
        ([["Season", "Matchday", "Points"], *([*name, figure] for name, figure in points.items())], {"Season": "early", "Matchday": "early", "step_run": "anew"}, "Sales by change", ["Season", "Matchday"], stepped(*by_season)),
        ([["Year", "Month", "Orders"], *([*name, figure] for name, figure in grid.items())], {"Year": "early", "Month": "early", "step_run": "on"}, "Sales by change", ["Year", "Month"], stepped(in_order(grid))),
        ([["Year", "Month", "Orders"], *([*name, figure] for name, figure in grid.items())], {"Year": "early", "Month": "early", "step_run": "on"}, "Sales by change of Year", ["Month", "Year"],
         stepped(*([((month, str(year)), grid[year, month]) for year in years] for month in months))),
        ([["Shop", *months, "Total"], *([shop, *figures, sum(figures)] for shop, figures in shops.items())], {"step_first_0": "Jan", "step_last_0": "Apr", "step_way_0": "early"}, "Sales by change", ["Shop", "Column heading"],
         stepped(*([((shop, month), figure) for month, figure in zip(months, figures)] for shop, figures in shops.items()))),
        ([["Year", *months], *([year, *(grid[year, month] for month in months)] for year in years)],
         {"Year": "early", "step_first_0": "Jan", "step_last_0": "Apr", "step_way_0": "early", "step_larger": "lines"}, "Sales by change", ["Year", "Column heading"], stepped(in_order(grid))),
        ([["Month", *years], *([month, *(grid[year, month] for year in years)] for month in months)], {"Month": "early", "step_larger": "heads"}, "Sales by change", ["Year", "Month"], stepped(in_order(grid))),
    ]
    for rows, read, tab, heads, expected in cases:
        upload = _upload_of("Sales", rows)
        prepared, laid = _laid_out(upload, steps=read)
        table = laid["by change", tab]
        view = _trail_record(prepared.catalog, Agg(N.COUNT, None, table.id))["views"][0]
        headers, shown, count = _sheet(view)
        assert view["label"] == "each figure of Sales less the one before it" and [head for _chip, head in headers][:len(heads)] == heads, (tab, headers)
        assert [(tuple(row[:len(heads)]), *map(float, row[len(heads):len(heads) + 3])) for row in shown] == [(names, now, was, now - was) for names, now, was in expected], (tab, rows[0], shown)
        assert _rearranged(view, (headers, shown, count), upload) == [], (tab, rows[0], _rearranged(view, (headers, shown, count), upload))
        at = len(heads)

        def broken(change):
            damaged = [list(row) for row in shown]
            change(damaged)
            return _rearranged(view, (headers, damaged, len(damaged)), upload)

        def exchanged(damaged):
            damaged[1][at:], damaged[2][at:] = shown[2][at:], shown[1][at:]

        def another(damaged):
            damaged[1][at - 1] = shown[2][at - 1]

        def of_another(damaged):      # a figure of a step further back, and the change from it
            was = float(shown[1][at + 1])
            damaged[2][at + 1:at + 4] = [f"{was:g}", f"{float(shown[2][at]) - was:g}", f"{100 * (float(shown[2][at]) - was) / was:.6g}%"]
        for how, change in {"two lines' figures": exchanged, "another step's name": another, "the figure two steps before": of_another, "a step left out": lambda damaged: damaged.pop(1)}.items():
            assert broken(change), (tab, rows[0], how)
    print("  PASS  a sheet of the changes between named steps is held to its upload, down the lines, over the figures and both")


def test_a_number_with_letters_after_it_stands_in_full_on_a_rearranged_sheet() -> None:
    """A sheet laid out anew holds "€110.5M" as 110500000, what the workbook's loading read its letters to say, and the
    contract, which reads no letters, holds it to that number times a power of a thousand; by change the two figures stand
    as the upload writes them and their difference is one of theirs. A figure or a change that is none of these is
    refused, as a decimal comma read as a thousands mark is ("4,02" is no 402). So is a figure with a sign of money or a
    minus written another way held to its own number: "US$57,500.00" is 57500, "–6" and "6-" are -6, and the contract,
    which knew "$", "€" and "£" before a figure alone, refused each right sheet of them. Made-up rows (2026-12-25)."""
    from engine.program import names as N
    from engine.program.language import Agg, Col
    from tests.test_datasets import _agrees, _rearranged, _sheet

    for shown, held, same in (("4.02", "4,02", True), ("402", "4,02", False), ("4,02", "4,02", True), ("1234", "1,234", True), ("1.234", "1,234", False), ("627848", "627 848", True),
                              ("51211,12", "51211,12", True), ("1200000000", "$1.2 billion", True), ("12000000", "$1.2 billion", False), ("18", "18th (q)", True), ("57500", "US$57,500.00", True),
                              ("5750", "US$57,500.00", False), ("57500000", "US$57.5m", True), ("1200", "₹1,200", True), ("1200", "1,200 €", True), ("-6", "–6", True), ("6", "–6", False), ("-6", "6-", True)):
        assert _agrees(shown, held) is same, (shown, held)
    clubs = _upload_of("Clubs", [["Club", 2019, 2020, 2021], ["Reds", "€110.5M", "€900K", "€77M"], ["Blues", "€2M", "€640K", "€3.5M"], ["Greens", "€45M", "€1.2M", "€800K"],
                                 ["Whites", "€9M", "€12M", "€20M"]])

    def says(_name, question, _state):
        return next(({option: 0.99} for letters, option in (("M", "g06"), ("K", "g03")) if f'"{letters}"' in question["instructions"] and option in question["criteria"]), {})
    prepared, laid = _laid_out(clubs, more=says)
    lines = {"by column": [["2019", "110500000", "2000000", "45000000", "9000000"], ["2020", "900000", "640000", "1200000", "12000000"], ["2021", "77000000", "3500000", "800000", "20000000"]],
             "by change": [["Reds", "2020", "€900K", "€110.5M", "-109600000", "-99.1855%"], ["Reds", "2021", "€77M", "€900K", "76100000", "8455.56%"]]}
    for way, shown in lines.items():
        table = laid[way, "Clubs"]
        names = _names(prepared.catalog, table.id)
        response = _response(prepared.catalog, program := Agg(N.MAX, Col(table.id, len(names) - 2 if way == "by change" else 1), table.id), _trail_record(prepared.catalog, program))
        view = response["views"][0]
        headers, rows, count = _sheet(view)
        assert view["op"] == "arrange" and rows[:len(shown)] == shown, (way, rows)
        assert _rearranged(view, (headers, rows, count), clubs) == [], (way, _rearranged(view, (headers, rows, count), clubs))
        for at, wrong in ((1, "110500001"), (1, "2000000")) if way == "by column" else ((4, "-109600001"), (2, "€640K")):
            damaged = [list(row) for row in rows]
            damaged[0][at] = wrong
            assert _rearranged(view, (headers, damaged, count), clubs), (way, wrong)
    for written, read in ((("US$57,500.00", "US$19,500.00", "US$1,250.00"), ["57500", "19500", "1250"]), (("1,200 €", "700 €", "500 €"), ["1200", "700", "500"]), (("–6", "4", "2-"), ["-6", "4", "-2"])):
        costs = _upload_of("Costs", [["Kind", 2019, 2020, 2021], ["Rent", *written], ["Food", 10, 20, 30], ["Fees", 7, 8, 9]])
        prepared, held = _laid_out(costs)
        table = held["by column", "Costs"]
        response = _response(prepared.catalog, program := Agg(N.MAX, Col(table.id, 1), table.id), _trail_record(prepared.catalog, program))
        headers, rows, count = _sheet(view := response["views"][0])
        assert [row[1] for row in rows] == read and _rearranged(view, (headers, rows, count), costs) == [], (written, rows, _rearranged(view, (headers, rows, count), costs))
        damaged = [[row[0], other, *row[2:]] for row, other in zip(rows, read[1:] + read[:1])]
        assert _rearranged(view, (headers, damaged, count), costs), (written, "figures of other years")
    print("  PASS  a number with letters after it stands in full on a rearranged sheet, and the contract holds it to the upload's")


def test_a_heading_named_by_a_figure_is_no_line_left_out() -> None:
    """The lines of a survey stand under what people spent, "$0", "$1 to $50", "$51 or more", and the sheet with the
    headings beside the lines names each line's: the row of "$0" holds a figure and heads lines, so the contract, which read
    it as a line left out, refused the right sheet ("In which spending groups did more people turn to legal sources than to
    illegal ones after legalization?", 2026-12-25). A line left out is still refused, the last of the heading of a figure
    too, as is a line under the heading of another. Made-up rows."""
    from engine.program import names as N
    from engine.program.language import Agg, Col
    from tests.test_datasets import _rearranged, _sheet

    survey = _upload_of("Survey", [["Source", "Before", "After"], ["$0", None, None], ["Illegal", 347, 313], ["Legal", 110, 143], ["Friends", 95, 101],
                                   ["$1 to $50", None, None], ["Illegal", 424, 375], ["Legal", 134, 693], ["Friends", 88, 79],
                                   ["$51 or more", None, None], ["Illegal", 800, 743], ["Legal", 355, 1212], ["Friends", 61, 52]])
    prepared, held = _laid_out(survey)
    table = held["with headings", "Survey"]
    names = _names(prepared.catalog, table.id)
    response = _response(prepared.catalog, program := Agg(N.MAX, Col(table.id, names.index("After")), table.id), _trail_record(prepared.catalog, program))
    headers, rows, count = _sheet(view := response["views"][0])
    assert (view["op"], view["label"]) == ("arrange", "the headings of Survey beside their lines") and len(rows) == 9, view
    assert rows[0][-3:] == ["Illegal", "347", "313"] and "0" in rows[0][:-3] and rows[3][-3:] == ["Illegal", "424", "375"], rows[:4]
    assert _rearranged(view, (headers, rows, count), survey) == [], _rearranged(view, (headers, rows, count), survey)
    exchanged = [[*rows[3][:-3], *rows[0][-3:]], *rows[1:3], [*rows[0][:-3], *rows[3][-3:]], *rows[4:]]
    for what, damaged in (("a line under $0", rows[1:]), ("the last line under $0", rows[:2] + rows[3:]), ("a line under $1 to $50", rows[:4] + rows[5:]), ("headings exchanged", exchanged)):
        assert _rearranged(view, (headers, damaged, len(damaged)), survey), what
    print("  PASS  a heading named by a figure is no line left out, and a line left out under it is refused")


def test_a_name_that_changed_over_the_periods_shows_the_latest_of_it() -> None:
    """By period and by change, a column that says something of the entity itself stands beside its name, the latest of it
    where a few changed theirs over the periods (engine/sheet/arranged.py _of_the_entity). The contract read a line's names
    together as one line's of the upload, and refused right sheets: two of 129 insurers had moved ("Which insurer based in
    Washington state gained the most members", 2026-12-25). One club of 20 moved from Oslo to Bern, and the last line of
    another writes no home: each keeps its lines, under its latest home. The home before the move, another's, none, two clubs'
    figures exchanged and another club's name are refused. Made-up rows."""
    from engine.program import names as N
    from engine.program.language import Agg
    from tests.test_datasets import _rearranged, _sheet

    towns, grid = ("Paris", "Rome", "Oslo", "Lima"), [["Club", "Home", "Year", "Members", "Staff"]]
    for at in range(20):
        for year in (2019, 2020, 2021):
            home = "Bern" if at == 6 and year > 2019 else "" if at == 9 and year == 2021 else towns[at % 4]
            grid.append([f"Club {at + 1}", home, year, 100 + 7 * at + 3 * (year - 2019) * (at + 1), 10 + at * (year - 2018)])
    upload = _upload_of("Clubs", grid)
    prepared, laid = _laid_out(upload)
    for way, moved in (("by period", [["Club 7", "Bern", "142", "163", "184", "16", "22", "28"]]),
                       ("by change", [["Club 7", "Bern", "2020", "163", "142", "21", "14.7887%", "22", "16", "6", "37.5%"], ["Club 7", "Bern", "2021", "184", "163", "21", "12.8834%", "28", "22", "6", "27.2727%"]])):
        table = laid[(way, "Clubs")]
        view = _trail_record(prepared.catalog, Agg(N.COUNT, None, table.id))["views"][0]
        headers, rows, lines = _sheet(view)
        of = {name: [at for at, row in enumerate(rows) if row[0] == name] for name in ("Club 3", "Club 7", "Club 10")}
        assert [rows[at] for at in of["Club 7"]] == moved and {rows[at][1] for at in of["Club 10"]} == {"Rome"}, (way, [rows[at] for at in (*of["Club 7"], *of["Club 10"])])
        assert _rearranged(view, (headers, rows, lines), upload) == [], (way, _rearranged(view, (headers, rows, lines), upload))

        def broken(change):
            damaged = [list(row) for row in rows]
            change(damaged)
            return _rearranged(view, (headers, damaged, lines), upload)

        def homed(name, home):
            return lambda damaged: [damaged[at].__setitem__(1, home) for at in of[name]]

        def exchanged(damaged):
            for one, other in zip(of["Club 3"], of["Club 7"]):
                damaged[one][2:], damaged[other][2:] = rows[other][2:], rows[one][2:]
        for how, change in {"the home before the move": homed("Club 7", "Oslo"), "another's home": homed("Club 7", "Lima"), "no home": homed("Club 10", None), "two clubs' figures": exchanged,
                            "another club's name": lambda damaged: [damaged[at].__setitem__(0, "Club 3") for at in of["Club 7"]]}.items():
            assert broken(change), (way, how)
    print("  PASS  a name that changed over the periods shows the latest of it, and the contract holds it there")


def test_the_sheet_contract_reads_the_items_of_a_cell_however_it_writes_them() -> None:
    """By item and by pair, the contract finds each line's item in the upload's own cell: a word joining the last to the
    others in any language, words in the brackets after an item, an item to a line of the cell, neighbouring lines that list
    the same, a tally that counts from 1, lines under headings, and a view cut before a cell's last item. Of each, a line
    left out, two items exchanged and, under headings, a line given another's heading are refused. Made-up rows."""
    from engine.program import names as N
    from engine.program.language import Agg
    from tests.test_datasets import _rearranged, _sheet

    listed = {
        "a word joins the last": [["Film", "Cast"], ["F1", "Ann Lee, Bo Day, y Cy Fox"], ["F2", "Di Orr, Ann Lee, y Eve Ash"], ["F3", "Cy Fox, Di Orr, Bo Day, y Ann Lee"], ["F4", "Ann Lee y Bo Day"],
                                  ["F5", "Sol y Luna Trio, Bo Day, y Eve Ash"], ["F6", "Eve Ash"]],
        "words in brackets": [["Match", "Scorers"], ["M1", "Day, Lee (pen.)"], ["M2", "Lee, Fox"], ["M3", "Fox (pen.), Day"], ["M4", "Orr"], ["M5", "Day (pen.), Fox"]],
        "an item to a line of the cell": [["Team", "Members"], ["T1", "Ann Lee\nBo Day\nCy Fox"], ["T2", "Bo Day\nDi Orr"], ["T3", "Cy Fox\nAnn Lee"], ["T4", "Di Orr\nCy Fox"]],
        "neighbours that list the same": [["Shift", "Crew"], ["Early", "Ann Lee; Bo Day"], ["Early", "Ann Lee; Bo Day"], ["Late", "Cy Fox; Ann Lee"], ["Late", "Bo Day; Cy Fox"], ["Late", "Cy Fox"],
                                          ["Late", "Ann Lee; Cy Fox"]],
        "a tally from 1": [["Match", "Scorers"], ["M1", "Day (1), Lee (2)"], ["M2", "Lee, Fox (1)"], ["M3", "Fox (3), Day (1)"], ["M4", "Orr"], ["M5", "Day (2), Fox"]],
        "under headings": [["Ship", "Crew", "Days"], ["North", "", ""], ["Elm", "Ann Lee; Bo Day", 5], ["Oak", "Bo Day; Di Orr", 3], ["Fir", "Di Orr; Ann Lee", 4],
                           ["South", "", ""], ["Ash", "Ann Lee; Cy Fox", 8], ["Yew", "Cy Fox; Bo Day", 6], ["Box", "Di Orr; Cy Fox", 2]],
    }
    held, damaged = 0, 0
    for case, grid in listed.items():
        upload = _upload_of("Lists", grid, **({"rowIndents": [[at, 2] for at in (2, 3, 4, 6, 7, 8)]} if case == "under headings" else {}))
        prepared, laid = _laid_out(upload)
        for way in ("by item", "by pair"):
            table = laid.get((way, "Lists"))
            assert table is not None, f"{case}: not laid out {way}"
            view = _trail_record(prepared.catalog, Agg(N.COUNT, None, table.id))["views"][0]
            headers, rows, lines = _sheet(view)
            heads = [head for _chip, head in headers]
            at = heads.index(grid[0][1])
            assert _rearranged(view, (headers, rows, lines), upload) == [], (case, way, rows)
            places, beside = dict(zip((column.col for column in table.columns), _names(prepared.catalog, table.id))), f"Other {heads[at]}" if way == "by pair" else f"{heads[at]}: number in brackets"
            assert places[table.layout.item] == heads[at] and places.get(table.layout.beside) == (beside if beside in heads else None), (case, way, table.layout.item, table.layout.beside)
            for shown in range(1, len(rows)):     # as a longer sheet is shown: its first lines, and how many it has
                assert _rearranged(view, (headers, rows[:shown], lines), upload) == [], (case, way, rows[:shown])
            held += 1
            other = next(there for there, row in enumerate(rows) if row[at] != rows[0][at] and row[0] != rows[0][0])
            swapped = [list(row) for row in rows]
            swapped[0][at], swapped[other][at] = rows[other][at], rows[0][at]
            broken = {"a line left out": rows[1:], "two items exchanged": swapped}
            if case == "under headings":
                assert heads[0] == "Heading 1" and rows[0][0] == "North", rows[:2]
                broken["another's heading"] = [["South", *row[1:]] if row[1] == "Elm" else row for row in rows]
            if beside in heads:     # someone else, or a number each cell writes: the upload's, and no reading of it
                read = [{**badge, "kind": "derived", "operation": "tally"} if head == beside else badge for head, badge in zip(heads, view["column_provenance"])]
                assert _rearranged({**view, "column_provenance": read}, (headers, rows, lines), upload), (case, way, "badged computed")
            for how, lines_shown in broken.items():
                assert _rearranged(view, (headers, lines_shown, len(lines_shown)), upload), (case, way, how, lines_shown)
                damaged += 1
    print(f"  PASS  the contract reads the items of {held} sheets however their cells write them, and refuses {damaged} damaged")


def test_the_sheet_contract_rejects_a_rearranged_sheet_broken_each_way() -> None:
    """The dataset suite's contract finds each shown cell on the upload, at the place its line and its column name, apart from
    the engine (tests/test_datasets.py _rearranged). Each trail below is a right one of _ways damaged once, and refused for
    that damage: the sheet left out while later sheets read its columns, declared or not; two cells, two names or two headers
    exchanged; a cell changed on every sheet with the answer after it; a line or a column left out, or shown twice; a column a
    later sheet reads missing; a figure under another heading or period; a change that is not the difference of the two figures
    beside it, or theirs but not the upload's; a year between two left out; a label that says another way, table or figure; a
    badge that calls an uploaded cell computed or a change uploaded; a sheet numbered out of turn. Then what a trail over any
    sheet shows, which the contract read for the first time here (2026-12-25): a verdict's word that is not its figure, and a
    sheet of cells beside their lines that loses or moves one."""
    from copy import deepcopy

    from tests.test_datasets import sheet_contract

    change, percent = "figure: change from the year before", "figure: percent change from the year before"

    def named(view):
        return [head for _chip, head in _sheet(view)[0]]

    def laid_sheet(response):
        return response["views"][0]

    def result_again(response):
        response["result"] = {"columns": list(response["views"][-1]["columns"]), "rows": deepcopy(response["views"][-1]["rows"])}

    def put(line, head, value):
        return lambda response: laid_sheet(response)["rows"][line].__setitem__(named(laid_sheet(response)).index(head), value)

    def exchange(one, other):
        """Two cells of the rearranged sheet, each a line and a header."""
        def damage(response):
            rows, heads = laid_sheet(response)["rows"], named(laid_sheet(response))
            (i, a), (k, b) = ((line, heads.index(head)) for line, head in (one, other))
            rows[i][a], rows[k][b] = rows[k][b], rows[i][a]
        return damage

    def everywhere(head, old, new):
        """A cell on every sheet that shows its column, and in the Result."""
        def damage(response):
            for view in response["views"]:
                for at in (at for at, name in enumerate(named(view)) if name == head):
                    for row in view["rows"]:
                        row[at] = new if str(row[at]) == old else row[at]
            result_again(response)
        return damage

    def headers(one, other):
        def damage(response):
            view = laid_sheet(response)
            a, b = (named(view).index(head) for head in (one, other))
            for held in (view["columns"], view["column_provenance"]):
                held[a], held[b] = held[b], held[a]
        return damage

    def without_line(at):
        def damage(response):
            laid_sheet(response)["rows"].pop(at)
            laid_sheet(response)["lines"] -= 1
        return damage

    def twice(at):
        def damage(response):
            laid_sheet(response)["rows"].insert(at, list(laid_sheet(response)["rows"][at]))
            laid_sheet(response)["lines"] += 1
        return damage

    def without_column(head, *sheets):
        """A column off the sheets at ``sheets``, places in the trail."""
        def damage(response):
            for view in (response["views"][at] for at in sheets):
                at = named(view).index(head)
                for held in (view["columns"], view["column_provenance"], *view["rows"]):
                    held.pop(at)
        return damage

    def left_out(response):
        gone = response["views"].pop(0)
        for view in response["views"]:
            view["inputs"] = [read for name in view["inputs"] for read in (gone["inputs"] if name == gone["name"] else [name])]

    def undeclared(response):
        response["deterministic"]["owed"]["arranged"] = []

    def labelled(text):
        """Another label, declared so."""
        def damage(response):
            laid_sheet(response)["label"] = text
            response["deterministic"]["owed"]["arranged"] = [text]
        return damage

    def badged(head, **badge):
        return lambda response: laid_sheet(response)["column_provenance"][named(laid_sheet(response)).index(head)].update(badge)

    def several(*changes):
        def damage(response):
            for one in changes:
                one(response)
        return damage

    def verdict(word):
        def damage(response):
            response["views"][-1]["rows"] = [[word]]
            result_again(response)
        return damage

    def cells_sheet(change_rows):
        def damage(response):
            view = response["views"][1]
            change_rows(view, named(view).index("cell"))
            view["lines"] = len(view["rows"])
        return damage

    def move_a_cell(view, cell):
        view["rows"][0][cell], view["rows"][1][cell] = view["rows"][1][cell], view["rows"][0][cell]

    ways = {
        "which year did Private first come above 100": {
            "the sheet left out": (left_out, "the sheets show []"),
            "the sheet left out and not declared": (several(left_out, undeclared), "'Year' is badged as the upload 'Table 20''s, which holds no such column"),
            "the sheet not declared": (undeclared, "the reading reads its upload laid out as []"),
            "two cells exchanged": (exchange((0, "Public"), (0, "Private")), "'Public' reads '80'"),
            "a cell changed on every sheet": (everywhere("Private", "130", "131"), "'Private' reads '131' for '2018' where the upload holds 130"),
            "a year changed": (put(0, "Year", "2015"), "reads '120'"),
            "two headers exchanged": (headers("Public", "Private"), "'Private' reads '120'"),
            "the first line left out": (without_line(0), "the upload's column of 120 is left out"),
            "a line between two left out": (without_line(1), "the upload's column of 150 is left out"),
            "a line twice": (twice(0), "a column shown twice"),
            "a column the filter reads left out": (without_column("Private", 0), "its label reads 'Private', which no earlier sheet shows"),
            "a column no sheet reads left out of each": (without_column("Fees", 0, 1), "the upload's line 'Fees' is left out"),
            "a column between two left out of each": (several(without_column("Private", 0, 1), lambda response: response["views"][1].update(label="where Year > 2017")),
                                                      "the upload's line 'Private' is left out"),
            "a column left out of the filtered sheet": (without_column("Fees", 1), "the upload 'Table 20''s columns ['Fees'] are not on the sheet"),
            "another way's label": (labelled("each heading of Table 20 a line"), "names no line and column of the upload"),
            "another table's label": (labelled("each column of Table 21 a line"), "is no way of laying out 'Table 20'"),
            "a label that says no way": (labelled("rearranged"), "is no way of laying out 'Table 20'"),
            "an uploaded column badged as computed": (badged("Public", kind="derived", source="Prereasoner", operation="change"), "'Public' is not badged the upload"),
            "a sheet of two uploads": (lambda response: laid_sheet(response).update(inputs=["Table 20", "Table 21"]), "is no way of gathering ['Table 20', 'Table 21']"),
            "the only one numbered 2": (lambda response: laid_sheet(response).update(logical_name="rearranged_2"), "numbered against the order of their tabs"),
        },
        "which office had the most Applied in 2019": {
            "a figure of another heading": (exchange((0, "Applied: 2019"), (1, "Applied: 2019")), "reads '11' for '2019'"),
            "two headings exchanged": (exchange((0, "Office"), (1, "Office")), "reads"),
            "a figure of another line": (headers("Basic: 2019", "Applied: 2019"), "reads"),
        },
        "Applied of all offices in 2018": {
            "a line under another heading": (put(1, "Heading 1", "South"), "'Basic' reads '7' for '2017' where the upload holds 4"),
            "a line left out": (without_line(4), "the upload's line 'Basic' is left out"),
            "a line twice": (twice(4), "'Basic' reads 'Basic' for 'Office' where the upload holds 'Applied'"),
        },
        "which office had the most in 2019": {
            "a figure of a line under it": (put(1, "2019", "11"), "'South' reads '11' for '2019' where the upload holds 19"),
            "two years exchanged": (headers("2017", "2018"), "reads '12' for '2018'"),
        },
        "which shop's sales rose most from 2021 to 2023": {
            "two periods exchanged": (headers("Sales 2021", "Sales 2023"), "reads '100' for 'Sales'"),
            "two figures exchanged": (headers("Sales 2022", "Visits 2022"), "reads"),
            "two names exchanged": (exchange((0, "Shop"), (2, "Shop")), "reads '100' for 'Sales'"),
            "a town of another shop": (put(0, "Town", "Umea"), "names no line of the upload"),
        },
        "which shop had the most visits in 2022": {
            "the label names another figure": (labelled("each period of Visits a column of Shop"), "reads '35' for 'Shop' where the upload holds"),
        },
        "which year saw the biggest drop in Public": {
            "a change on every sheet that is not their difference": (everywhere(change, "-60", "-50"), "'figure' changes by '-50'"),
            "a figure and the one before it exchanged": (exchange((1, "figure"), (1, "figure, the year before")), "'figure' changes by '-60'"),
            "a percent of another line": (put(0, percent, "30%"), "'figure' changes by '30' ('30%')"),
            "figures that agree and are not the upload's": (several(put(1, "figure", "100"), put(1, change, "-50"), put(1, percent, "-33.3333%")), "reads '100' for 'figure'"),
            "a year between two left out": (without_line(1), "follows 2017, and 2018 is left out"),
            "two kinds exchanged on each of their lines": (several(*(exchange((at, "Kind"), (at + 6, "Kind")) for at in range(3))), "'Fees, 2017' reads '150' for 'figure'"),
            "a change badged as the upload's": (badged(change, kind="input", source="upload", table="Table 20"), "is not badged computed"),
            "the figure before badged as computed": (badged("figure, the year before", kind="derived", operation="change"), "is not badged the upload"),
        },
        "did North rise every year": {
            "the verdict turned": (verdict("Yes"), "not 't_calculated''s lines on the columns both show"),
            "a verdict of no word": (verdict(None), "not 't_calculated''s lines on the columns both show"),
            "a fall made a rise on every sheet": (everywhere(change, "-3", "3"), "'figure' changes by '3'"),
        },
        "how many days did Ann Lee's cases take": {
            "an item of another line": (exchange((0, "Officers"), (3, "Officers")), "'Cy Fox' is no item of 'Officers' on its line of the upload"),
            "a figure of another line": (exchange((0, "Days"), (2, "Days")), "'Ann Lee' is no item of 'Officers' on its line of the upload"),
            "an item left out": (without_line(5), "'di' of 'di orr; bo day; cy fox' is left out"),
            "a line of the upload left out": (without_line(2), "the upload's line of 'bo day' is left out"),
            "an item twice": (twice(0), "'Ann Lee' is no item of 'Officers' on its line of the upload"),
            "two items of a cell exchanged on one line": (put(0, "Officers", "Bo Day"), "'Bo Day' is no item of 'Officers' on its line of the upload"),
        },
        "how many goals did Lee score": {
            "a number another item holds": (put(0, "Scorers: number in brackets", "2"), "'Day' reads '2' for 'Scorers: number in brackets' where the upload's brackets hold None"),
            "a number no item holds": (put(1, "Scorers: number in brackets", "1"), "'Lee' reads '1' for 'Scorers: number in brackets' where the upload's brackets hold 2"),
            "a 1 no cell writes badged as the upload's": (badged("Scorers: number in brackets", kind="input", source="upload", table="Matches"), "is badged the upload where a 1 beside 'Day' is no cell of it"),
        },
        "who has worked with Ann Lee": {
            "someone of another line beside an item": (put(0, "Other Officers", "Cy Fox"), "'Ann Lee' beside 'Cy Fox' is no item of 'Officers'"),
            "a pair left out": (without_line(6), "'di orr; bo day; cy fox' has other pairs than"),
            "one alone beside another": (put(2, "Other Officers", "Ann Lee"), "'Bo Day' beside 'Ann Lee' is no item of 'Officers'"),
        },
        "which of Public and Private was higher in 2016": {
            "two cells of a line exchanged": (cells_sheet(move_a_cell), "is no cell of its line"),
            "a cell left out": (cells_sheet(lambda view, _cell: view["rows"].pop(3)), "15 lines of cells from 't_rearranged''s 16 filled ones"),
            "the step left out": (left_out, "the sheets show []"),
        },
        "which of the single rent most": {
            "a column under another's heading": (put(0, "Heading 1", "Single"), "'Single' stands over no column that 'Married No kids' names"),
            "two headings exchanged": (exchange((0, "Heading 1"), (2, "Heading 1")), "'Single' stands over no column that 'Married No kids' names"),
            "a heading left blank": (put(0, "Heading 2", None), "['no'] of 'Married No kids' stands in no column of its header's levels"),
            "the two levels exchanged": (headers("Heading 1", "Heading 2"), "headings not numbered from the outermost"),
            "a level left out": (without_column("Heading 2", 0), "stands in no column of its header's levels"),
            "two names exchanged": (exchange((0, "A"), (1, "A")), "'No kids' stands over no column that 'Married Kids' names"),
            "two names exchanged with what stands over them": (several(exchange((0, "A"), (1, "A")), exchange((0, "Heading 2"), (1, "Heading 2"))), "'Rent' reads '212' for 'Married Kids' where the upload holds 145"),
            "two figures exchanged": (exchange((0, "Rent"), (1, "Rent")), "'Rent' reads '145' for 'Married No kids' where the upload holds 212"),
            "a column left out": (without_line(1), "the upload's column of 145 is left out"),
            "a column twice": (twice(0), "a column shown twice"),
            "the other way's label": (labelled("each group of columns of Homes a line"), "'Rent' names no line of the upload"),
        },
        "whose lowest and highest trust lie furthest apart": {
            "a figure of another group": (exchange((0, "Trust: Low"), (1, "Trust: Low")), "'Trust: Low' reads '35' for 'Day crew' where the upload holds 50"),
            "two columns of the groups exchanged": (headers("Trust: Low", "Trust: High"), "'Trust: High' reads '50' for 'Day crew' where the upload holds 58"),
            "two lines of the upload exchanged": (headers("Trust: Low", "Safety: Low"), "'Safety: Low' reads '50' for 'Day crew' where the upload holds 67"),
            "two groups' names exchanged": (exchange((0, "A"), (1, "A")), "'Trust: Share' reads '54' for 'Night crew' where the upload holds 41"),
            "a name of no group": (put(0, "A", "Share"), "'Trust: Share' names no line of the upload"),
            "a group left out": (without_line(1), "the upload's column of 41 is left out"),
            "a group twice": (twice(0), "a column shown twice"),
            "a line of the upload left out": (several(*(without_column(f"Safety: {part}", 0) for part in ("Share", "Low", "High"))), "the upload's line 'Safety' is left out"),
            "a column of every line left out": (several(*(without_column(f"{line}: Share", 0) for line in ("Trust", "Safety"))), "the upload's column of 54 is left out"),
            "a column of one line left out": (without_column("Safety: Share", 0), "'Safety' stands without its 'Share'"),
            "the other way's label": (labelled("each column of Crews a line"), "'Safety: Low' reads '67' for 'Day crew', a place the upload does not have"),
        },
    }
    cases = {case["asked"]: case for case in _ways()}
    held = {}
    passed, otherwise = [], []
    for asked, damages in ways.items():
        case = cases[asked]
        prepared, laid = _laid_out(case["upload"], peers=case.get("peers", ()))
        program = _reading(case, prepared, laid)
        held[asked] = intact = _response(prepared.catalog, program, _served_record(prepared.catalog, program))
        assert sheet_contract(intact, [case["upload"]]) == [], (asked, sheet_contract(intact, [case["upload"]]))
        for way, (damage, because) in damages.items():
            damaged = deepcopy(intact)
            damage(damaged)
            refused = sheet_contract(damaged, [case["upload"], SITES])
            if not refused:
                passed.append(f"{asked}: {way}")
            elif not any(because in line for line in refused):
                otherwise.append(f"{asked}: {way}: {refused[:3]}")
    assert not passed, f"the contract let a broken rearranged sheet pass: {passed}"
    assert not otherwise, f"refused, not for its damage: {otherwise}"
    print(f"  PASS  the sheet contract rejects a rearranged sheet broken each of {sum(map(len, ways.values()))} ways, each for its damage, the trails themselves breaking nothing")


def _moved(node, table, places):
    """A program over "t0" as the same program over ``table``, whose column for each of t0's is at ``places``."""
    from engine.program.language import Col

    if isinstance(node, Col):
        return Col(table, places[node.position])
    if dataclasses.is_dataclass(node):
        held = {field.name: getattr(node, field.name) for field in dataclasses.fields(node)}
        return dataclasses.replace(node, **{name: tuple(places[at] for at in value) if name == "peers" and value else table if value == "t0" else _moved(value, table, places)
                                            for name, value in held.items()})
    return tuple(_moved(one, table, places) for one in node) if isinstance(node, tuple) else node


def test_every_program_form_reads_a_rearranged_sheet() -> None:
    """The census's events with a heading over the lines of each season, laid out with the headings beside them: its columns are
    the events' own and the heading's, so each form of the census that reads the events alone reads them there. Each shows the
    rearranged sheet first, runs alike on both emitters, says nothing in the engine's words, and is held by the dataset
    suite's contract as run and as served."""
    from tests.test_datasets import sheet_contract

    _catalog, uploads, cases = _census()
    events = uploads[0]
    grid = [events["columns"], ["Spring"], *events["rows"][:3], ["Autumn"], *events["rows"][3:]]
    seasons = {"name": "Events", "columns": events["columns"], "rows": [[*row, *[""] * (len(events["columns"]) - len(row))] for row in grid[1:]],
               "grid": {"name": "Events", "rows": [[int(cell) if cell.isdigit() else cell for cell in row] for row in grid], "rowStyles": [[1, 1, 1, 0, 0], [5, 1, 1, 0, 0]]}}
    prepared, laid = _laid_out(seasons)
    catalog, table = prepared.catalog, laid[("with headings", "Events")].id
    names = _names(catalog, table)
    assert names == ["Heading 1", *events["columns"]], names
    failures, read = [], 0
    for title, program in cases:
        if any(f"'t{other}'" in repr(program) for other in range(1, len(uploads))):
            continue     # a form of another upload: the desks, the tickets, the trips, the staff or the calls
        moved = _moved(program, table, {at: names.index(name) for at, name in enumerate(events["columns"])})
        run, served = (_response(catalog, moved, record(catalog, moved)) for record in (_trail_record, _served_record))
        if [view["op"] for view in run["views"]].index("arrange") or [view["op"] for view in run["views"]].count("arrange") != 1:
            failures.append(f"{title}: {[view['op'] for view in run['views']]}")
        failures += [f"{title}: {line}" for line in _census_breaks(run["views"], run, [seasons])] + [f"{title}, served: {line}" for line in sheet_contract(served, [seasons])]
        read += 1
    assert not failures, failures
    assert read > 150, f"{read} forms read the events alone"
    print(f"  PASS  {read} program forms over a table laid out anew show its rearranged sheet first and keep the contract")


def _undated(record):
    """A run's record without how long it took."""
    return {key: _undated(value) for key, value in record.items() if not key.endswith("_ms")} if isinstance(record, dict) else \
        [_undated(value) for value in record] if isinstance(record, list) else record


def test_a_reading_of_the_sheet_as_it_lies_shows_no_rearranged_sheet() -> None:
    """The step stands exactly where the program reads a table laid out anew. Contrast: each upload here is laid out other ways
    at its preparation too, and a reading of it as it lies declares no rearranged sheet and serves the record it serves where
    nothing is laid out anew (every sheet, label, badge and query of it). Such a trail shown with a rearranged sheet no
    reading declares is refused."""
    from copy import deepcopy
    from unittest.mock import patch

    import engine.prepared as prepared_module
    import engine.program.answer as path
    from engine.program import names as N
    from engine.program.language import Agg, Breakdown, Col, Compare, Equals, Rank, RowArithmetic, Show
    from tests.test_datasets import sheet_contract

    readings = {
        "Table 20": lambda c: [Agg(N.SUM, c["2018"], "t0", (Compare(c["2019"], N.GT, 100),)), Rank(N.ENTITY_LINE, "t0", N.HIGHEST, (), c["2019"], (c["Kind"],)),
                               Show("t0", (c["2017"],), (Equals(c["Kind"], "fees"),))],
        "Offices": lambda c: [Agg(N.SUM, c["2018"], "t0", (Equals(c["Office"], "basic"),)), Rank(N.ENTITY_LINE, "t0", N.HIGHEST, (), RowArithmetic(c["2019"], "-", c["2017"]), (c["Office"],))],
        "Shops": lambda c: [Breakdown(N.SUM, c["Sales"], "t0", keys=(c["Shop"],)), Rank(N.ENTITY_LINE, "t0", N.HIGHEST, (Equals(c["Year"], 2022),), c["Visits"], (c["Shop"],))],
    }
    checked = 0
    for upload in (KINDS, OFFICES, SHOPS):
        prepared, laid = _laid_out(upload)
        with patch.dict(prepared_module._WORKBOOKS, clear=True), patch.object(path, "ArrangedWays", lambda *a: {}):
            plain, none = _laid_out(upload)
        assert laid and not none, upload["name"]
        columns = {name: Col("t0", at) for at, name in enumerate(_names(prepared.catalog))}
        for program in readings[upload["name"]](columns):
            record = _served_record(prepared.catalog, program)
            response = _response(prepared.catalog, program, record)
            assert "arrange" not in [view["op"] for view in record["views"]] and response["deterministic"]["owed"]["arranged"] == [], (upload["name"], program)
            assert record["views"][0]["inputs"] == [upload["name"]], record["views"][0]["inputs"]
            assert _undated(record) == _undated(_served_record(plain.catalog, program)), f"{upload['name']}: {program} is another trail beside the tables laid out anew"
            assert sheet_contract(response, [upload]) == [], sheet_contract(response, [upload])
            checked += 1
            # a rearranged sheet beside it, which the reading does not read: the first case over this upload has one
            case = next(case for case in _ways() if case["upload"] is upload)
            other = _reading(case, prepared, laid)
            shown = deepcopy(response)
            shown["views"].insert(0, _response(prepared.catalog, other, _served_record(prepared.catalog, other))["views"][0])
            refused = sheet_contract(shown, [upload])
            assert any("the reading reads its upload laid out as []" in line for line in refused), (upload["name"], refused)
    print(f"  PASS  {checked} readings of a sheet as it lies show no rearranged sheet, and the trail they had")


def test_each_table_laid_out_anew_stands_on_a_sheet_of_its_own() -> None:
    """A reading of two uploads laid out anew shows each on its own sheet, in the order of the tabs, numbered from the second on
    as every step is that comes twice (SR18): "rearranged", "rearranged_2". One of a table laid out anew and one as it lies
    shows the first alone, and the other's first sheet reads the upload. Each is refused with its sheets numbered or placed out
    of the order of their tabs, or with one of the two left out."""
    from copy import deepcopy

    from engine.program import names as N
    from engine.program.language import Agg, Calc, Col, Equals

    prepared, laid = _laid_out(KINDS, SITES)
    catalog, uploads = prepared.catalog, [KINDS, SITES]
    kinds, sites = laid[("by column", "Table 20")].id, laid[("by column", "Table 21")].id
    K, S, own = ({name: Col(table, at) for at, name in enumerate(_names(catalog, table))} for table in (kinds, sites, "t1"))
    public = Agg(N.SUM, K["Public"], kinds, (Equals(K["Year"], 2018),))

    both = Calc(public, N.MINUS, Agg(N.SUM, S["Harbour"], sites, (Equals(S["Year"], 2018),)))
    response = _response(catalog, both, _served_record(catalog, both))
    first, second = response["views"][:2]
    assert [(view["op"], view["name"], view["logical_name"], view["label"], view["inputs"]) for view in (first, second)] == [
        ("arrange", "t_rearranged", "rearranged", "each column of Table 20 a line", ["Table 20"]),
        ("arrange", "t_rearranged_2", "rearranged_2", "each column of Table 21 a line", ["Table 21"])], [(view["name"], view["label"]) for view in response["views"]]
    assert _sheet(second) == ([("Table 21", head) for head in ("Year", "Harbour", "Hill", "Lake")],
                              [["2016", "3", "2", "7"], ["2017", "4", "2", "5"], ["2018", "6", "1", "8"], ["2019", "5", "4", "9"]]), _sheet(second)
    assert "arrange" not in [view["op"] for view in response["views"][2:]] and response["views"][-1]["rows"] == [[84]], "90 of Public in 2018 less Harbour's 6"
    assert response["deterministic"]["owed"]["arranged"] == ["each column of Table 20 a line", "each column of Table 21 a line"]
    assert not (broken := _census_breaks(response["views"], response, uploads)), broken

    beside = Calc(public, N.MINUS, Agg(N.SUM, own["2018"], "t1", (Equals(own["Site"], "harbour"),)))
    mixed = _response(catalog, beside, _served_record(catalog, beside))
    assert [view["logical_name"] for view in mixed["views"] if view["op"] == "arrange"] == ["rearranged"] and mixed["deterministic"]["owed"]["arranged"] == ["each column of Table 20 a line"]
    assert [view["inputs"] for view in mixed["views"] if view["op"] == "filter"] == [["t_rearranged"], ["Table 21"]], [(view["op"], view["inputs"]) for view in mixed["views"]]
    assert mixed["views"][-1]["rows"] == [[84]] and not (broken := _census_breaks(mixed["views"], mixed, uploads)), broken

    from tests.test_datasets import sheet_contract
    turned = deepcopy(response)
    turned["views"][:2] = [turned["views"][1], turned["views"][0]]
    alone = deepcopy(response)
    alone["views"].pop(1)
    renumbered = deepcopy(response)
    for view, name in zip(renumbered["views"][:2], ("rearranged_2", "rearranged")):
        view["logical_name"] = name
    for damaged, because in ((turned, "against the order of their tabs"), (renumbered, "against the order of their tabs"), (alone, "the sheets show ['each column of Table 20 a line']")):
        refused = sheet_contract(damaged, uploads)
        assert any(because in line for line in refused), (because, refused)
    print("  PASS  each table laid out anew stands on its own sheet, numbered, beside one read as it lies")


def test_a_compound_questions_part_keeps_its_rearranged_sheet() -> None:
    """A part of a compound question decided over a table laid out anew brings its sheet into the fused analysis
    (engine/decomposition.py build_decomposed_plan takes each part's trail), headed as the part's own and read by its sheets
    alone; the part decided on the sheet as it lies reads the upload."""
    from unittest.mock import Mock

    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    from engine.decomposition import build_decomposed_plan
    from engine.deterministic import DeterministicAnalysis, ExecutionMode
    from engine.prepared import SharedConnection
    from engine.program import names as N
    from engine.program.language import Col, Rank
    from engine.program.lowering import to_query
    from engine.sql_ast import render_query
    from engine.sql_candidate import ScoredQuery
    from engine.sql_rank import PoolSelection
    from engine.tables import StoreNames
    from tests.test_datasets import sheet_contract

    prepared, laid = _laid_out(KINDS)
    catalog, years = prepared.catalog, laid[("by column", "Table 20")].id
    tables = RequestTables(catalog)
    A, O = ({name: Col(table, at) for at, name in enumerate(_names(catalog, table))} for table in (years, "t0"))
    parts = {"top 2 years by Public": Rank(N.ENTITY_GROUP, years, N.HIGHEST, (), key=A["Year"], function=N.SUM, measure=A["Public"], count=2),
             "top 1 kind by 2019": Rank(N.ENTITY_GROUP, "t0", N.HIGHEST, (), key=O["Kind"], function=N.SUM, measure=O["2019"], count=1)}

    def select(part, _tables):
        query = to_query(parts[part], catalog)
        return PoolSelection((ScoredQuery(query, render_query(query), 1.0, ("a reading",)),), (0,), 0, programs=(parts[part],), rows=(((1,),),), catalog=catalog, tables=tables)

    planner, catalogs = Mock(), []
    planner.select_query.side_effect, planner.guard.return_value = select, (True, None)
    proposal = {"subquestions": [{"id": "years", "question": "top 2 years by Public"}, {"id": "kinds", "question": "top 1 kind by 2019"}],
                "merges": [{"id": "pairs", "op": "cross", "inputs": ["years", "kinds"]}], "output": "pairs", "grain": "one pair"}
    plan = build_decomposed_plan(planner, "answer", [], (), proposal, question="the top 2 years by Public and the top 1 kind by 2019", catalogs=catalogs)
    shared = SharedConnection(tables.connection)
    record = DeterministicAnalysis(plan, conversation_schema="main", dataset_version="sheet", names=StoreNames(catalogs[0])).run(
        create_engine("sqlite+pysqlite://", creator=lambda: shared, poolclass=StaticPool), mode=ExecutionMode.VERIFY, estimated_rows=5).record()
    views = {view["name"]: view for view in record["views"]}
    sheet = views["answer_years_rearranged"]
    assert record["views"][0] is sheet and (sheet["op"], sheet["label"], sheet["inputs"]) == ("arrange", "each column of Table 20 a line", ["Table 20"]), sheet
    assert _sheet(sheet)[1] == _ways()[0]["lines"], _sheet(sheet)
    readers = [view for view in record["views"] if "Table 20" in view["inputs"]]
    assert [view["op"] for view in readers] == ["arrange", "group_agg"] and "2019" in str(readers[1]["columns"]), [(view["name"], view["inputs"]) for view in record["views"]]
    assert [row[:2] for row in record["views"][-1]["rows"]] == [["2019", 210], ["2017", 150]], record["views"][-1]
    assert sheet_contract({"views": record["views"], "deterministic": record, "decomposition": proposal}, [KINDS]) == []
    print("  PASS  a compound question's part keeps its rearranged sheet")


def test_a_compound_questions_part_keeps_the_other_tabs_sheets() -> None:
    """A part of a compound question that reads what another tab's rows come to in the currency it wants brings that tab's
    sheets with it, its rates and its amounts, and the sheet that shows the totals names the last of them by the name it has in
    the fused analysis (engine/decomposition.py renames each stage of a part, and what a view is added up of with it)."""
    from unittest.mock import Mock

    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    from engine.currency_intent import CURRENCY_OWN
    from engine.decomposition import build_decomposed_plan
    from engine.deterministic import DeterministicAnalysis, ExecutionMode
    from engine.prepared import SharedConnection
    from engine.program import names as N
    from engine.program.closed import Rolled
    from engine.program.language import Col, Rank
    from engine.program.lowering import to_query
    from engine.program.rolled import rolled
    from engine.sql_ast import render_query
    from engine.sql_candidate import ScoredQuery
    from engine.sql_rank import PoolSelection
    from engine.tables import StoreNames
    from tests.test_datasets import sheet_contract

    customers = {"name": "customers", "columns": ["Customer", "Limit"], "rows": [["Ann", "90"], ["Bob", "400"], ["Cy", "25"]]}
    links = RequestLinks({"orders": tuple(ORDERS["columns"]), "customers": tuple(customers["columns"])}, (PLACE,), (), (KEY,), (MONEY,))
    dollars = _connected("USD", orders=ORDERS, customers=customers, links=links, said={Col("t0", 2): CURRENCY_OWN}, days={})[3].catalog
    catalog = rolled(dollars, (Rolled("t0", 0, "t1", Col("t0", _names(dollars).index(f"Amount{ARROW}USD")), ()),))
    tables, ordered = RequestTables(catalog), Col("t1", len(catalog.table("t1").columns) - 1)
    parts = {"top 2 customers by orders": Rank(N.ENTITY_GROUP, "t1", N.HIGHEST, (), key=Col("t1", 0), function=N.SUM, measure=ordered, count=2),
             "top 2 cities by Amount": Rank(N.ENTITY_GROUP, "t0", N.HIGHEST, (), key=Col("t0", 1), function=N.MAX, measure=Col("t0", 2), count=2)}

    def select(part, _tables):
        query = to_query(parts[part], catalog)
        return PoolSelection((ScoredQuery(query, render_query(query), 1.0, ("a reading",)),), (0,), 0, programs=(parts[part],), rows=(((1,),),), catalog=catalog, tables=tables)

    planner, catalogs = Mock(), []
    planner.select_query.side_effect, planner.guard.return_value = select, (True, None)
    proposal = {"subquestions": [{"id": "orders", "question": "top 2 customers by orders"}, {"id": "cities", "question": "top 2 cities by Amount"}],
                "merges": [{"id": "pairs", "op": "cross", "inputs": ["orders", "cities"]}], "output": "pairs", "grain": "one pair"}
    plan = build_decomposed_plan(planner, "answer", [], (), proposal, question="the top 2 customers by orders and the top 2 cities by Amount", catalogs=catalogs)
    shared = SharedConnection(tables.connection)
    record = DeterministicAnalysis(plan, conversation_schema="main", dataset_version="sheet", names=StoreNames(catalogs[0])).run(
        create_engine("sqlite+pysqlite://", creator=lambda: shared, poolclass=StaticPool), mode=ExecutionMode.VERIFY, estimated_rows=5).record()
    views = {view["name"]: view for view in record["views"]}
    totals = next(view for view in record["views"] if any(head == f"total of Amount{ARROW}USD in orders" for _table, head in _sheet(view)[0]))
    assert totals["inputs"][0] == "customers" and set(totals["inputs"][1:]) <= set(views) and len(totals["inputs"]) == 2, (totals["inputs"], list(views))
    assert sheet_contract({"views": record["views"], "deterministic": record, "decomposition": proposal}, [ORDERS, customers]) == []
    print("  PASS  a compound question's part keeps the other tab's sheets")


def test_a_percent_reads_alike_from_the_rearranged_sheet_to_the_answer() -> None:
    """A cell the upload writes "21.9%" is held as the fraction 0.21899999999999997, which the answer writes "21.9%" again
    (engine/program/execute.py answered). Laid out anew, it stands on no sheet but the derived ones, so each of them writes it
    as the upload does (engine/tables.py StoreNames.value), and a change of one as its answer does."""
    from engine.program import names as N
    from engine.program.language import Col, Compare, Rank

    prepared, laid = _laid_out(CLINICS)
    catalog = prepared.catalog
    years, steps = laid[("by column", "Clinics")], laid[("by change", "Clinics")]
    A, B = ({name: Col(table.id, at) for at, name in enumerate(_names(catalog, table.id))} for table in (years, steps))
    highest = Rank(N.ENTITY_LINE, years.id, N.HIGHEST, (Compare(A["Ash"], N.LT, 0.3),), A["Birch"], (A["Year"], A["Ash"]))
    response = _response(catalog, highest, _served_record(catalog, highest))
    sheet, kept, answer = response["views"]
    assert _sheet(sheet) == ([("Clinics", head) for head in ("Year", "Ash", "Birch", "Cedar")],
                             [["2021", "21.9%", "7.5%", "40%"], ["2022", "33.3%", "8.1%", "38.5%"], ["2023", "12%", "9%", "41.2%"]]), _sheet(sheet)
    assert kept["rows"] == [["2021", "21.9%", "7.5%", "40%"], ["2023", "12%", "9%", "41.2%"]], kept["rows"]
    assert (answer["columns"], answer["rows"]) == (["Year", "Ash", "Birch"], [["2023", "12%", "9%"]]), (answer["columns"], answer["rows"])
    assert not (broken := _census_breaks(response["views"], response, [CLINICS])), broken
    change = next(name for name in B if name.endswith("change from the year before") and "percent" not in name)
    rose = Rank(N.ENTITY_LINE, steps.id, N.HIGHEST, (), B[change], (B["Clinic"], B["Year"]))
    risen = _response(catalog, rose, _served_record(catalog, rose))
    lines = _sheet(risen["views"][0])[1]
    assert lines[0] == ["Ash", "2022", "33.3%", "21.9%", "0.114", "52.0548%"], lines[0]
    assert risen["views"][-1]["rows"] == [["Ash", "2022", "0.114"]], risen["views"][-1]["rows"]
    assert not (broken := _census_breaks(risen["views"], risen, [CLINICS])), broken
    print("  PASS  a percent reads alike from the rearranged sheet to the answer")


def test_a_workbook_kept_for_its_conversation_keeps_how_its_tables_are_laid_out() -> None:
    """A large workbook's preparation is stored and read back by another instance (engine/prepared.py workbook_blob), and a
    question answered over a table laid out anew there shows the sheets it shows here: what each such table is of (its Layout,
    a change's two figures) is stored with it."""
    from engine.prepared import workbook_blob, workbook_from_blob

    for case in (_ways()[0], _ways()[6], _ways()[-1]):
        prepared, laid = _laid_out(case["upload"], peers=case.get("peers", ()))
        blob = workbook_blob(prepared)
        assert blob is not None, "the reader refuses a class the preparation holds"
        kept = workbook_from_blob(blob)
        program = _reading(case, prepared, laid)
        assert program.table not in kept.catalog.by_id
        kept.catalog.hold(kept.arranged[case["way"]].catalog)      # as a question that reads it does
        assert kept.catalog.table(program.table).layout == laid[(case["way"], case["upload"]["name"])].layout
        assert _undated(_served_record(kept.catalog, program)) == _undated(_served_record(prepared.catalog, program)), case["asked"]
    print("  PASS  a stored workbook keeps how its tables are laid out")


def _given(kind, program, rows, words, mark):
    """An answer of the Decisions path as it leaves the choice, of one program (engine/program/answer.py Answer)."""
    import engine.program.answer as path

    return path.Answer(kind=kind, program=program, rows=rows, read_as=words, mass=mark, uncertain=(), listed_read_as=(words,), listed_rows=(rows,), listed_answers=(words,),
                       probabilities={}, tokens=1, listed_programs=(program,), pick=0, mark=mark, sure=mark > 0.95)


def _served_given(upload, asked, readings, undecided, loading=None):
    """The served entry's response to ``asked`` over ``upload`` (engine/tables.py TableQuery.serve), badged as the server
    badges it (engine/provenance.py). How each layout is read is given (``readings``: {way: its answer}, "" the sheet as it
    lies, ``undecided`` any other), so nothing asks a model; ``loading`` answers the calls of the workbook's loading, none
    of them by default."""
    import engine.program.answer as path
    from engine.deterministic.context import analysis_execution_context
    from engine.provenance import ProvenanceContext
    from tests.test_sql_ast import _hermetic_planner

    real, path._answered = path._answered, lambda question, prepared, tables, active_sheet=None, asked=None, told=None, currency=None: readings.get(prepared.way, undecided)
    try:
        with analysis_execution_context({"slug": "answer", "revision": 1}, "c_" + "0" * 32, execution_mode="verify"):
            response = _with_transport(FakeTransport(loading or (lambda *a: {})), lambda: _hermetic_planner().serve([dict(upload)], asked))
    finally:
        path._answered = real
    assert response["error"] is None and response["valid"], response["error"]
    return ProvenanceContext([upload], uploaded_count=1).decorate_response(response)


def _people_linked(uploads, keys, answers):
    """(the plain preparation, the connected one) of ``uploads`` (name, header, rows), tabs linked by ``keys`` ((tab, column, other tab, other
    column)), whose loading call about names is answered by ``answers`` ({question: {option: p}}, or a FakeTransport's rule), and every other call by nothing."""
    _use_fake_reader()
    tables = normalize_tables([{"name": name, "columns": header, "rows": [[str(cell) for cell in row] for row in rows]} for name, header, rows in uploads])
    held = {name: header for name, header, _rows in uploads}
    links = RequestLinks({name: tuple(header) for name, header in held.items()}, (), (),
                         tuple(KeyLink(tab, column, held[tab].index(column), other, to, held[other].index(to)) for tab, column, other, to in keys), ())
    with scratch_database() as database:
        key, plain = _with_transport(FakeTransport(answers if callable(answers) else lambda name, question, state: answers.get(name, {})), lambda: prepared_workbook(tables))
        return plain, connected_workbook(key, plain, links, database.connection, None)[1]


PEOPLE_SALES = ("Sales", ["Sale", "Customer", "Amount"], [["s1", "101", 40], ["s2", "102", 25], ["s3", "101", 10], ["s4", "103", 30], ["s5", "102", 20], ["s6", "190", 5], ["s7", "103", 25], ["s8", "102", 9]])
PEOPLE_CUSTOMERS = ("Customers", ["ID", "First Name", "Last Name", "City"], [["101", "Bo", "Day", "Hull"], ["102", "Ann", "Lee", "York"], ["103", "Ann", "Lee", "Leeds"], ["104", "Cy", "Fox", "Hull"]])
PEOPLE_NAMED = {"person_t1_1": {"first": 0.97}, "person_t1_2": {"last": 0.96}, "line_t1": {"c01": 0.5, "c02": 0.45}, "line_t0": {NONE: 0.98}}


def test_a_thing_given_by_its_key_is_given_with_the_name_another_tab_holds_for_it() -> None:
    """"Which customer spent the most" over sales that hold a customer's number was answered "C201", and grouped by the first
    name the customers' tab holds, two of them one (made-up sheets, 2026-12-25: 9 of 28 such questions right). The name a
    key stands for is the other tab's column that names its lines (closed.names_record), the whole name where it stands in
    two columns, and it is shown beside the key (engine/program/naming.py): ranked, broken down, listed and shown. Two
    customers called Ann Lee are two, told apart by their numbers, and a sale of a customer nobody listed stays that
    customer's, with no name. Contrastive: a question that names the last name alone keeps it, and a table with no key
    says its own columns. Negative: where no column names the lines nothing is added."""
    from engine.program import names as N
    from engine.program.execute import run, run_dual
    from engine.program.language import Agg, Breakdown, Col, Equals, Groups, Rank, Show
    from engine.program.naming import with_names
    from engine.program.output import cells_used, formula, read_as
    from tests.test_program import _same
    _plain, linked = _people_linked([PEOPLE_SALES, PEOPLE_CUSTOMERS], [("Sales", "Customer", "Customers", "ID")], PEOPLE_NAMED)
    catalog = linked.catalog
    at = lambda table, name: Col(table, next(column.position for column in catalog.table(table).columns if column.name == name))     # noqa: E731
    who, amount, sale = at("t0", "Customer"), at("t0", "Amount"), at("t0", "Sale")
    name = at("t0", f"Customer{ARROW}First Name and Last Name")
    assert catalog.names == {("t0", who.position): name.position, ("t1", 0): at("t1", "First Name and Last Name").position}, catalog.names
    assert catalog.shared_names == {("t0", name.position): who.position, ("t1", at("t1", "First Name and Last Name").position): 0}
    tables = RequestTables(catalog)

    def said(program):
        shown = with_names(program, catalog)
        rows = run(shown, tables).rows
        assert _same(rows, run_dual(shown, tables).rows), (read_as(shown, catalog), rows, run_dual(shown, tables).rows)
        return [tuple(row) for row in rows], read_as(shown, catalog)
    top = Rank(N.ENTITY_GROUP, "t0", key=who, function=N.SUM, measure=amount, count=5)
    assert said(top)[0] == [("103", "Ann Lee", 55.0), ("102", "Ann Lee", 54.0), ("101", "Bo Day", 50.0), ("190", None, 5.0)], said(top)
    # by the name alone the two Ann Lees were one, with 109: the reading's key is the name two of them share
    assert said(dataclasses.replace(top, key=name))[0] == said(top)[0]
    each, words = said(Breakdown(N.COUNT, None, "t0", (name,)))
    assert sorted(each, key=str) == [("101", "Bo Day", 2), ("102", "Ann Lee", 3), ("103", "Ann Lee", 2), ("190", None, 1)] and "Customer, with its First Name and Last Name," in words, (each, words)
    kept, words = said(Groups("t0", who, N.COUNT, (), None, N.GT, 1, listing=True))
    assert sorted(kept) == [("101", "Bo Day"), ("102", "Ann Lee"), ("103", "Ann Lee")], kept
    assert said(Groups("t0", name, N.COUNT, (), None, N.GT, 1))[0] == [(3,)], "three customers, two of them called alike"
    assert said(Agg(N.COUNT_DISTINCT, name, "t0"))[0] == [(4,)] and said(Rank(N.ENTITY_LINE, "t0", measure=amount, shown=(who,)))[0] == [("101", "Bo Day", 40.0)]
    assert said(Show("t1", (at("t1", "ID"),), (), listing=True))[0][0] == ("101", "Bo Day")
    # the cells behind it stand each on its own tab, and one of the same tab is written into the formula
    first = with_names(Show("t0", (who,), (Equals(sale, "s2"),)), catalog)
    assert cells_used(first, tables, ()) == ("'Sales'!B3", "'Customers'!B3") and cells_used(Show("t0", (at("t0", f"Customer{ARROW}City"),), (Equals(sale, "s2"),)), tables, ()) == ("'Customers'!D3",)
    towns = Groups("t1", at("t1", "ID"), N.COUNT, (), None, N.GE, 1, listing=True, named=at("t1", "City"))
    assert formula(towns, tables).endswith(",HSTACK(g,XLOOKUP(g,'Customers'!A2:A5,'Customers'!D2:D5)))") and "'Customers'!D3" in cells_used(towns, tables, ()), formula(towns, tables)
    # contrastive: what is asked by the last name, the city or the sale's own number is shown as it is
    for program in (Breakdown(N.COUNT, None, "t1", (at("t1", "Last Name"),)), Rank(N.ENTITY_LINE, "t0", measure=amount, shown=(sale,)), Agg(N.COUNT, None, "t0"),
                    Breakdown(N.SUM, amount, "t0", (at("t0", f"Customer{ARROW}City"),)), Rank(N.ENTITY_GROUP, "t0", key=who, function=N.SUM, measure=amount, figure=True)):
        assert with_names(program, catalog) == program, read_as(with_names(program, catalog), catalog)
    # negative: nothing names the lines
    _plain, bare = _people_linked([PEOPLE_SALES, (*PEOPLE_CUSTOMERS[:2], [*PEOPLE_CUSTOMERS[2], ["105", "Di", "Orr", "Bath"]])], [("Sales", "Customer", "Customers", "ID")], {})
    assert not bare.catalog.names and with_names(top, bare.catalog) == top
    print("  PASS  a thing given by its key is given with the name another tab holds for it")


def test_a_key_into_its_own_tab_and_one_a_key_reaches_say_their_names() -> None:
    """"Who is Rosa Diaz's boss" was answered "E11" and "Who manages Design" "E12" (made-up sheets, 2026-12-25): the staff
    list's own line for the boss was never read, and the staff name their department, a department its manager by a staff
    number, a ring of keys whose one side took the other's columns before those had the names its keys reach. The boss's
    name stands beside "Reports to", the manager's beside "Department -> Manager", and beside the departments' own Manager.
    Negative: what a picked line's key reaches (the captain's goals) is no copy of the players' column, so the late
    reading of one is not the other's (closed.copies_alike)."""
    from engine.program.closed import copies_alike
    from engine.program.execute import run, run_dual
    from engine.program.language import Col, Equals, Show
    from engine.program.naming import with_names
    from engine.program.output import read_as
    staff = ("Staff", ["Staff ID", "Name", "Reports to", "Department", "Salary"],
             [["E10", "Nora Bell", "", "D1", 180], ["E11", "Omar Voss", "E10", "D2", 120], ["E12", "Pia Lund", "E10", "D3", 110], ["E14", "Rosa Diaz", "E11", "D2", 80], ["E15", "Sam Cole", "E11", "D2", 70], ["E18", "Vic Stone", "E12", "D3", 75]])
    departments = ("Departments", ["Department ID", "Department", "Manager"], [["D1", "Head Office", "E10"], ["D2", "Finance", "E11"], ["D3", "Design", "E12"]])
    keys = [("Staff", "Department", "Departments", "Department ID"), ("Departments", "Manager", "Staff", "Staff ID"), ("Staff", "Reports to", "Staff", "Staff ID")]
    _plain, linked = _people_linked([staff, departments], keys, {"line_t0": {"c01": 0.98}, "line_t1": {"c01": 0.97}})
    catalog = linked.catalog
    tables = RequestTables(catalog)
    at = lambda table, name: Col(table, next(column.position for column in catalog.table(table).columns if column.name == name))     # noqa: E731
    boss, manager = at("t0", "Reports to"), at("t0", f"Department{ARROW}Manager")
    assert catalog.names[("t0", boss.position)] == at("t0", f"Reports to{ARROW}Name").position
    assert catalog.names[("t0", manager.position)] == at("t0", f"Department{ARROW}Manager{ARROW}Name").position
    assert catalog.names[("t1", 2)] == at("t1", f"Manager{ARROW}Name").position
    rosa, design = Equals(at("t0", "Name"), "rosa diaz"), Equals(at("t0", f"Department{ARROW}Department"), "design")
    for program, right in ((Show("t0", (boss,), (rosa,)), [("E11", "Omar Voss")]), (Show("t0", (manager,), (design,)), [("E12", "Pia Lund")]),
                           (Show("t1", (Col("t1", 2),), (Equals(Col("t1", 1), "finance"),)), [("E11", "Omar Voss")])):
        shown = with_names(program, catalog)
        rows = [tuple(row) for row in run(shown, tables).rows]
        assert rows == right and rows == [tuple(row) for row in run_dual(shown, tables).rows], (read_as(shown, catalog), rows)
    assert catalog.picks == {("t0", boss.position), ("t1", 2)}, catalog.picks
    assert catalog.picked("t0", at("t0", f"Reports to{ARROW}Salary").position) and not catalog.picked("t0", at("t0", f"Department{ARROW}Department").position)
    read = {f"measure:t0.{at('t0', 'Salary').position}": 5.0}
    held = copies_alike(read, catalog)
    assert held == read, ("the salary asked is each person's, and neither their boss's nor their manager's", held)
    print("  PASS  a key into its own tab and one a key reaches say their names")


def test_the_top_groups_figure_stands_before_it_on_the_result_alone() -> None:
    """"How many goals did the top scorer score" answers 15, of Ann Lee: the figure first (engine/program/execute.py
    answer_order), where the sheets it comes from hold the group first. The Result's words were laid on them by place
    alone, so the sheet of each player's total read "total Goals | Player" over "Ann Lee | 15", and the 15 was badged the
    upload's and the name computed (2026-12-25; every answer of this form). Each sheet heads and badges a column as what it
    holds, and the dataset suite's contract holds the whole, beside what ran too. Contrast: the player asked, whose Result
    stands in the sheets' own order."""
    import engine.program.answer as path
    from engine.program import names as N
    from engine.program.language import Col, Rank
    from tests.test_datasets import observe_execution, sheet_contract

    goals = _upload_of("Goals", [["Player", "Club", "Goals"], ["Ann Lee", "Reds", 5], ["Bo Day", "Blues", 3], ["Ann Lee", "Blues", 4], ["Cy Fox", "Reds", 2], ["Bo Day", "Reds", 1], ["Ann Lee", "Reds", 6]])
    top = Rank(N.ENTITY_GROUP, "t0", key=Col("t0", 0), function=N.SUM, measure=Col("t0", 2))
    busiest = dataclasses.replace(top, function=N.COUNT, measure=None)
    for asked, program, shown, badged, (words, totals) in (
            ("how many goals did the top scorer score", dataclasses.replace(top, figure=True), [[15, "Ann Lee"]], ["derived", "input"], ("total Goals", [15, 4, 2])),
            ("how many games did the busiest player play", dataclasses.replace(busiest, figure=True), [[3, "Ann Lee"]], ["derived", "input"], ("number of lines", [3, 2, 1])),
            ("who scored the most goals", top, [["Ann Lee", 15]], ["input", "derived"], ("total Goals", [15, 4, 2]))):
        given = _given(path.ANSWERED, program, tuple(tuple(row) for row in ([["Ann Lee", shown[0][0]]] if program.figure else shown)), asked, 0.97)
        with observe_execution() as evidence:
            response = _served_given(goals, asked, {"": given}, given)
        result, total = response["result"], next(view for view in response["views"] if view["op"] == "group_agg")
        assert result["columns"] == ([words, "Player"] if program.figure else ["Player", words]) and result["rows"] == shown, (asked, result)
        assert [badge["kind"] for badge in result["column_provenance"]] == badged, (asked, result["column_provenance"])
        assert total["columns"] == ["Player", words] and total["rows"] == [[name, figure] for name, figure in zip(("Ann Lee", "Bo Day", "Cy Fox"), totals)], (asked, total)
        assert [badge["kind"] for badge in total["column_provenance"]] == ["input", "derived"], (asked, total["column_provenance"])
        broken = sheet_contract(response, [goals], evidence=evidence)
        assert len(evidence) == 1 and broken == [], (asked, broken)
    print("  PASS  the top group's figure stands before it on the Result alone")


def test_a_reply_writes_percents_codes_and_places_as_a_person_does() -> None:
    """The average growth of each region was told "0.0825" and "0.21", "by how much does Dell's growth exceed Cedar's"
    "0.48", a ZIP "94,105" and a card's number "9,000,111,122,223,331" (the outside review, 2026-12-26). Through the served
    entry to the words of its reply (engine/tables.py, output.reply_unit, answer_presentation.terminal_reply): a figure of
    a column written in percent is told in percent alone, of each group, of the top one, and where one such figure is taken
    from another; a margin and a change are by what they are, whatever the question calls them; a number of a column of
    codes, one written "02139" or with more digits than a sheet's number keeps, stands as it is written, the highest of
    them and a list of them too. Each column of an answer is told in its own unit (one unit was said of them all, so the
    average growth beside the total sales of each region was 0.0825 still): lowest and highest side by side, both ends of a
    ranking, a median, a percentile and a deviation, and a figure among percents that leaves its sign out (0.5 beside "45%").
    A figure rounded as the question asks keeps its places and parts its thousands: 2.675 was "2.68" and 102,000 "102000".
    Contrastive: an amount and a total are grouped as before, how many different ZIPs there are is a number, one growth
    over another is how many times, and a year beside the percents stays a year, their average rounded too. Negative: a
    place in a ranking by growth or by margin is never a percentage, whatever the question asks for, nor is a percent less
    a plain number."""
    import engine.program.answer as path
    from engine.answer_presentation import terminal_reply
    from engine.program import names as N
    from engine.program.language import Agg, Breakdown, Calc, Col, Equals, Named, Rank, RowArithmetic, Show, Stated
    from mcp_server.engine_client import shape_reason_response

    stores = _upload_of("Stores", [["Store", "Region", "Growth", "Margin", "ZIP", "Card", "Sales", "Costs", "Units", "Opened"],
                                   ["Ash", "North", "12.5%", "8%", "94105", "9000111122223331", 41000, 30000, 12, 1987], ["Birch", "North", "4%", "10%", "02139", "9000111122223342", 38500, 35000, 8, 1999],
                                   ["Cedar", "South", "-3%", "2.5%", "60611", "9000111122223324", 12250, 9000, 20, 2004], ["Dell", "South", "45%", "0.5%", "73301", "9000111122223353", 9800, 9900, 5, 2011]])
    t, (store, region, growth, margin, zipped, card, sales, costs, units, opened) = "t0", (Col("t0", at) for at in range(10))
    kept, rise = (RowArithmetic(RowArithmetic(sales, N.MINUS, costs), N.OVER, whole) for whole in (sales, costs))
    at = lambda column, name: Show(t, (column,), (Equals(store, name),))     # noqa: E731
    top = lambda **more: Rank(N.ENTITY_GROUP, t, N.HIGHEST, (), growth, key=region, function=N.AVG, **more)     # noqa: E731

    def told(program, asked, upload=stores):
        given = dataclasses.replace(_given(path.ANSWERED, program, (("x",),), "x", 0.97), thing=asked)
        return terminal_reply(shape_reason_response(_served_given(upload, "x", {"": given}, given), None))

    for program, right in (
            (Agg(N.AVG, growth, t), "14.63%"), (at(growth, "dell"), "45%"), (Breakdown(N.AVG, growth, t, (region,)), "- Region: North; average Growth: 8.25%\n- Region: South; average Growth: 21%"),
            (top(), "Region: South; average Growth: 21%"), (top(figure=True), "average Growth: 21%; Region: South"), (Breakdown(N.MAX, growth, t, (opened,), (Equals(region, "north"),)), "- Opened: 1987; highest Growth: 12.5%\n- Opened: 1999; highest Growth: 4%"),
            (Calc(at(growth, "dell"), N.MINUS, at(growth, "cedar")), "48%"), (Calc(at(growth, "dell"), N.PLUS, at(margin, "cedar")), "47.5%"), (Calc(Agg(N.MAX, growth, t), N.MINUS, Agg(N.AVG, growth, t)), "30.38%"),
            (Agg(N.RATIO, kept, t, (Equals(store, "ash"),)), "26.83%"), (Agg(N.RATIO, rise, t, (Equals(store, "ash"),)), "36.67%"), (Rank(N.ENTITY_LINE, t, N.LOWEST, (), rise, (store,)), "Store: Dell; (Sales minus Costs) over Costs: -1.01%"),
            (Breakdown(N.RATIO, kept, t, (region,)), "- Region: North; (Sales minus Costs) over Sales: 18.24%\n- Region: South; (Sales minus Costs) over Sales: 14.29%"),
            (at(zipped, "ash"), "94105"), (at(zipped, "birch"), "02139"), (Agg(N.MAX, zipped, t), "94105"), (at(card, "ash"), "9000111122223331"), (Agg(N.MIN, card, t), "9000111122223324"),
            (Show(t, (zipped,), (Equals(region, "south"),), listing=True), "- 60611\n- 73301"), (Agg(N.COUNT_DISTINCT, zipped, t), "4"),
            (at(sales, "ash"), "41,000"), (Agg(N.SUM, sales, t), "101,550"), (Breakdown(N.SUM, sales, t, (region,)), "- Region: North; total Sales: 79,500\n- Region: South; total Sales: 22,050"),
            (Calc(at(growth, "dell"), N.OVER, at(growth, "ash")), "3.60"), (Calc(at(growth, "dell"), N.MINUS, at(units, "ash")), "-11.55"),
            # several figures, each in its own unit
            (Breakdown(N.AVG, growth, t, (region,), also=((N.SUM, sales),)), "- Region: North; average Growth: 8.25%; total Sales: 79,500\n- Region: South; average Growth: 21%; total Sales: 22,050"),
            (Breakdown(N.MIN, growth, t, (region,), also=((N.MAX, growth), (N.MIN, opened))), "- Region: North; lowest Growth: 4%; highest Growth: 12.5%; lowest Opened: 1987\n- Region: South; lowest Growth: -3%; highest Growth: 45%; lowest Opened: 2004"),
            (Breakdown(N.MIN, growth, t, also=((N.MAX, growth),)), "lowest Growth: -3%; highest Growth: 45%"), (Rank(N.ENTITY_LINE, t, N.HIGHEST, (), growth, (store,), ends=True), "- Store: Dell; Growth: 45%\n- Store: Cedar; Growth: -3%"),
            (Rank(N.ENTITY_GROUP, t, N.HIGHEST, (), margin, key=region, function=N.AVG), "Region: North; average Margin: 9%"), (Rank(N.ENTITY_LINE, t, N.HIGHEST, (), opened, (store,)), "Store: Dell; Opened: 2011"),
            (Breakdown(N.SUM, sales, t, (zipped,), (Equals(region, "north"),)), "- ZIP: 94105; total Sales: 41,000\n- ZIP: 02139; total Sales: 38,500"), (Show(t, (growth, zipped, opened), (Equals(store, "birch"),)), "Growth: 4%; ZIP: 02139; Opened: 1999"),
            (Agg(N.MEDIAN, growth, t), "8.25%"), (Agg(N.PERCENTILE, growth, t, level=75), "20.63%"), (Agg(N.DEVIATION, growth, t), "21.22%"),
            # one figure rounded as asked
            (Stated(Agg(N.SUM, sales, t), places=-3), "102,000"), (Stated(Agg(N.SUM, units, t), places=-1), "50"), (Stated(Agg(N.AVG, opened, t), places=0), "2000")):
        assert told(program, N.A_NUMBER) == right, (told(program, N.A_NUMBER), right, program)
    trials = _upload_of("Trials", [["Trial", "Rate", "Mark"], ["a1", "45%", 2.5], ["b2", "62%", 2.75], ["c3", "0.5", 2.7], ["d4", "8%", 2.75], ["e5", "3%", 2.6], ["f6", "30%", 2.75]])
    trial, rate, mark = (Col(t, place) for place in range(3))
    for program, right in ((Rank(N.ENTITY_LINE, t, N.HIGHEST, (), rate, (trial,), count=3), "- Trial: b2; Rate: 62%\n- Trial: c3; Rate: 50%\n- Trial: a1; Rate: 45%"), (Show(t, (rate,), (Equals(trial, "c3"),)), "50%"),
                           (Stated(Agg(N.AVG, mark, t), places=3), "2.675"), (Stated(Agg(N.COUNT, None, t), places=-1), "10")):
        assert told(program, N.A_NUMBER, trials) == right, (told(program, N.A_NUMBER, trials), right, program)
    for program, right in ((Rank(N.ENTITY_LINE, t, N.HIGHEST, (), growth, place=Named(store, "cedar")), "4"), (top(place=Named(region, "north")), "2"), (Rank(N.ENTITY_LINE, t, N.HIGHEST, (), kept, place=Named(store, "cedar")), "2")):
        assert [told(program, asked) for asked in (N.A_NUMBER, N.A_PERCENT)] == [right, right], (told(program, N.A_PERCENT), right, program)
    print("  PASS  a reply writes percents, codes and places as a person does")


def test_amounts_written_in_millions_are_added_in_full_and_told_as_the_sheet_writes_them() -> None:
    """"How much did each region raise" over "$1.2 million" and "$3 million" was answered 1.7 for the North (made-up
    startups, 2026-12-26): one word apart after every number was taken for its unit, and nothing asked. The loading asks
    what the word says (closed.suffix_records), and a million is read in full (compiler._read_lettered): a total, the average,
    each region's and the top one's are told so, "more than two million" keeps the three above it, and a line's own amount is
    told as the sheet writes it. Contrastive: loads written "1.2 kg", whose word is a unit, are added as they are written.
    Negative: where nothing says what the word is, the numbers stay as they stand, as those of a unit do."""
    import engine.program.answer as path
    from engine.answer_presentation import terminal_reply
    from engine.program import names as N
    from engine.program.language import Agg, Breakdown, Calc, Col, Compare, Equals, Rank, Show
    from mcp_server.engine_client import shape_reason_response

    amounts = {"Alba": ("North", "1.2"), "Birch": ("South", "3"), "Cove": ("North", "0.5"), "Dune": ("East", "2.25"), "Elm": ("South", "7"), "Fen": ("West", "1")}
    t, (name, region, amount) = "t0", (Col("t0", at) for at in range(3))
    of = lambda one: Show(t, (amount,), (Equals(name, one),))     # noqa: E731

    def told(tab, sign, word, says, program):
        """The reply to ``program`` over the amounts written with ``sign`` and ``word``, the loading reading the word as ``says``."""
        upload = _upload_of(tab, [["Name", "Region", "Amount"], *([one, place, f"{sign}{number} {word}"] for one, (place, number) in amounts.items())])
        given = _given(path.ANSWERED, program, (("x",),), "x", 0.97)
        return terminal_reply(shape_reason_response(_served_given(upload, "x", {"": given}, given, lambda name, question, _state: {says: 0.97} if says and "g07" in question["criteria"] and name.startswith("c") else {}), None))

    above = lambda limit: Agg(N.COUNT, None, t, (Compare(amount, N.GT, limit),))     # noqa: E731
    total, top = Agg(N.SUM, amount, t), Rank(N.ENTITY_GROUP, t, N.HIGHEST, (), amount, key=region, function=N.SUM)
    for tab, sign, word, says, asked in (
            ("Startups", "$", "million", "g06", ((total, "14,950,000"), (Agg(N.AVG, amount, t), "2,491,666.67"), (top, "Region: South; total Amount: 10,000,000"), (above(2_000_000.0), "3"), (Calc(of("elm"), N.MINUS, of("alba")), "5,800,000"),
                                                 (Breakdown(N.SUM, amount, t, (region,)), "- Region: North; total Amount: 1,700,000\n- Region: South; total Amount: 10,000,000\n- Region: East; total Amount: 2,250,000\n- Region: West; total Amount: 1,000,000"),
                                                 (Rank(N.ENTITY_LINE, t, N.HIGHEST, (), amount, (name,)), "Name: Elm; Amount: $7 million"), (of("alba"), "$1.2 million"))),
            ("Lorries", "", "kg", "unit", ((total, "14.95"), (top, "Region: South; total Amount: 10"), (above(2.0), "3"), (Rank(N.ENTITY_LINE, t, N.HIGHEST, (), amount, (name,)), "Name: Elm; Amount: 7 kg"), (of("alba"), "1.2 kg"))),
            ("Unread", "$", "million", None, ((total, "14.95"), (above(2.0), "3"), (of("alba"), "$1.2 million")))):
        for program, right in asked:
            assert (reply := told(tab, sign, word, says, program)) == right, (tab, reply, right)
    print("  PASS  amounts written in millions are added in full and told as the sheet writes them")


def test_an_answer_over_a_table_laid_out_anew_is_served_with_its_sheet() -> None:
    """The step through the served entry (engine/tables.py TableQuery.serve): the sheet's own layout undecided and its columns
    as lines decided, the response shows the rearranged sheet first, declares it, and is held whole by the dataset suite's
    contract once badged as the server badges it (engine/provenance.py). Contrast: the same question decided on the sheet as it
    lies is served with no such sheet. How each layout is read is given here, so nothing asks a model."""
    import engine.program.answer as path
    from engine.program import names as N
    from engine.program.language import Col, Rank
    from tests.test_datasets import sheet_contract

    case = _ways()[0]
    prepared, laid = _laid_out(KINDS)
    over_years = _reading(case, prepared, laid)
    lying = {name: Col("t0", at) for at, name in enumerate(_names(prepared.catalog))}
    as_it_lies = Rank(N.ENTITY_LINE, "t0", N.HIGHEST, (), lying["2018"], (lying["Kind"],))

    lies, undecided = (_given(path.ERRED, as_it_lies, ((130.0, "Private"),), "the kind with the most in 2018", mark) for mark in (0.1, 0.05))
    years = _given(path.ANSWERED, over_years, ((130.0, 2018.0),), "the year with the lowest Private above 100", 0.97)
    response = _served_given(KINDS, case["asked"], {"": lies, "by column": years}, undecided)
    assert [(view["op"], view["label"]) for view in response["views"]] == [("arrange", "each column of Table 20 a line"), ("filter", "where Private > 100 and Year is a number"), ("topn", "top results")], \
        [(view["op"], view["label"]) for view in response["views"]]
    assert _sheet(response["views"][0]) == ([("Table 20", head) for head in case["heads"]], case["lines"]), _sheet(response["views"][0])
    assert response["result"]["rows"] == [["130", 2018]] and response["deterministic"]["owed"]["arranged"] == ["each column of Table 20 a line"], response["result"]
    assert [(badge["kind"], badge.get("source"), badge.get("table")) for badge in response["result"]["column_provenance"]] == [("input", "upload", "Table 20")] * 2, response["result"]["column_provenance"]
    assert sheet_contract(response, [KINDS]) == [], sheet_contract(response, [KINDS])

    plain = _served_given(KINDS, case["asked"], {"": _given(path.ANSWERED, as_it_lies, ((130.0, "Private"),), "the kind with the most in 2018", 0.97), "by column": years}, undecided)
    assert [view["op"] for view in plain["views"]] == ["topn"] and plain["deterministic"]["owed"]["arranged"] == [] and plain["result"]["rows"] == [["Private", 130]], plain["result"]
    assert sheet_contract(plain, [KINDS]) == [], sheet_contract(plain, [KINDS])
    print("  PASS  an answer over a table laid out anew is served with its sheet first")


def test_a_table_is_not_counted_by_the_name_each_of_its_own_lines_has() -> None:
    """"Sort the suppliers by number of products, biggest first" was each supplier's one line on the suppliers, and "list the
    shippers from most orders to fewest" the one line each shipper has there, likely correct (2026-12-25). Where the lines
    of another table name them by a key, their own table is counted, ranked or kept by their names on no list: what the
    other table records of each is. Contrastive: the other table's lines by the same names, the customers by their tier,
    and a total by name. Negative: a workbook without a key counts by any name."""
    from engine.program.decoder import Decoder
    from engine.program.language import Agg, Breakdown, Col, Groups, Rank
    from engine.program.names import COUNT, ENTITY_GROUP, GT, HIGHEST, SUM
    from engine.program.scoring import Reading
    _key, plain, _ckey, connected = _connected()
    catalog = connected.catalog
    names = _names(catalog)
    owned, held = Col("t1", 0), Col("t0", 0)
    assert names[0] == "Customer" and catalog.identities[("t0", 0)] == ("t1", 0)
    decoder = Decoder(catalog)
    assert owned in decoder.once_each and held not in decoder.once_each, decoder.once_each
    count = lambda key: (Rank(ENTITY_GROUP, key.table, HIGHEST, (), None, key=key, function=COUNT), Breakdown(COUNT, None, key.table, (key,)), Groups(key.table, key, COUNT, op=GT, number=2.0, listing=True))     # noqa: E731
    tier = Col("t1", 1)
    from engine.program.decoder import _Search
    from engine.program.scoring import DEFAULT_WEIGHTS
    for late in (False, True):
        search = _Search(decoder, Reading({}), DEFAULT_WEIGHTS, late, late)
        assert not any(search.stands(program) for program in count(owned)) and all(search.stands(program) for program in (*count(held), *count(tier)))
        assert search.stands(Rank(ENTITY_GROUP, "t0", HIGHEST, (), Col("t0", 2), key=held, function=SUM)) and search.stands(Agg(COUNT, None, "t1"))
    # a table with one day a line: its lines by the day are one of each, by a part of the day they are not
    from engine.program.names import GRAIN_WEEKDAY
    decoder.__dict__["once_each"] = frozenset({owned, tier})
    search = _Search(decoder, Reading({}), DEFAULT_WEIGHTS, True, True)
    kept = Groups("t1", tier, COUNT, op=GT, number=2.0, listing=True)
    assert not search.stands(kept) and search.stands(dataclasses.replace(kept, grain=GRAIN_WEEKDAY)) and search.stands(dataclasses.replace(count(tier)[0], grain=GRAIN_WEEKDAY)) and search.stands(dataclasses.replace(count(tier)[1], grain=GRAIN_WEEKDAY))
    alone = _Search(Decoder(plain.catalog), Reading({}), DEFAULT_WEIGHTS, True, True)
    assert not alone.decoder.once_each and all(alone.stands(program) for program in count(owned))


def test_keys_that_run_in_a_ring_have_one_column_that_stands_for_them_all() -> None:
    """A price list, the stock and a forecast in thousands each list a shop's products, and the keys between them run in a
    ring: the prices' products into the stock's, the stock's into the forecast's, the forecast's into the prices'. Each was
    held to be the next one's copy and no two to be one, and the unit of what such a key reaches was looked for round and
    round: every question over the workbook ended in an error (2026-12-29). One of the three stands for them all, so what
    the forecast says keeps its thousands on every tab, a word read as one tab's product is read as each tab's, and no tab's
    lines are counted by the product each is of. Contrastive: two keys that end at the forecast, whose products stand for the
    others'; the stock's, which the prices refer to and which refer on, still name one line each. Negative: with no key each
    column is its own."""
    from engine.program.answer import prepare_catalog
    from engine.program.closed import copies_alike
    from engine.program.decoder import Decoder
    from engine.program.execute import run, run_dual
    from engine.program.language import Agg, Col, Compare
    from engine.program.names import GT, SUM
    from engine.program.output import read_as
    from tests.test_program import _same
    prices = ("Prices", ["Product", "Price"], [["Mug", 5], ["Cap", 12], ["Pen", 2], ["Bag", 20]])
    stock = ("Stock", ["Product", "On hand"], [["Cap", 40], ["Mug", 130], ["Bag", 8], ["Pen", 500]])
    forecast = ("Forecast", ["Product", "Sales"], [["Pen", 3.5], ["Bag", 1.25], ["Mug", 7], ["Cap", 2]])
    keys = [("Prices", "Product", "Stock", "Product"), ("Stock", "Product", "Forecast", "Product"), ("Forecast", "Product", "Prices", "Product")]
    products = [Col(table, 0) for table in ("t0", "t1", "t2")]
    for held, roots in ((keys, {("t1", 0): ("t0", 0), ("t2", 0): ("t0", 0)}), (keys[1:] + keys[:1], {("t1", 0): ("t0", 0), ("t2", 0): ("t0", 0)}), (keys[:2], {("t0", 0): ("t2", 0), ("t1", 0): ("t2", 0)}), ([], {})):
        _plain, linked = _people_linked([prices, stock, forecast], held, {})
        catalog = prepare_catalog(linked.catalog, scales={"t2": 3}).catalog
        assert {key: root for key, root in catalog.identities.items() if key[1] == 0} == roots and all(root not in catalog.identities for root in catalog.identities.values()), (held, catalog.identities)
        assert Decoder(catalog).once_each >= frozenset(products[1:] if len(held) == 2 else products if held else ()), (held, Decoder(catalog).once_each)
        read = copies_alike({"key:t1.0": 5.0}, catalog)
        assert {name for name, score in read.items() if score == 5.0} == {f"key:{column.name}" for column in (products if held else products[1:2])}, (held, read)
        summed = 0
        for table in catalog.tables:
            columns = {column.name.split(ARROW)[-1]: column.position for column in table.columns}
            assert all(table.scale_of(position) == (3 if name == "Sales" else 0) for name, position in columns.items() if name != "Product"), (held, table.tab, columns, table.units)
            if {"Price", "Sales"} <= columns.keys():
                figure, tables = Agg(SUM, table.col(columns["Sales"]), table.id, (Compare(table.col(columns["Price"]), GT, 4.0),)), RequestTables(catalog)
                rows = [tuple(row) for row in run(figure, tables).rows]
                both = [tuple(row) for row in run_dual(figure, tables).rows]
                assert _same(rows, both) and _same(rows, [(10.25,)]), (held, read_as(figure, catalog), rows, both)
                summed += 1
        assert summed >= (2 if len(held) == 3 else 1 if held else 0), (held, "what the forecast says of the products over 4")
    print("  PASS  keys that run in a ring have one column that stands for them all")


def _uploads_of(*sheets):
    return [{"name": name, "columns": list(header), "rows": [[str(cell) for cell in row] for row in rows]} for name, header, rows in sheets]


def _asked_of_two_tabs(questions, reads, more, sheets=None, keys=(KeyLink("Expenses", "Category", 1, "Budget", "Category", 0),), silent="", meant=""):
    """(the responses of the served entry to ``questions`` over ``sheets`` linked by ``keys``, or over the expenses and the
    budgets, linked by their category, the questions asked, {name: words}); ``silent``: the calls of questions named so go
    unanswered (tests/test_answer.py); ``meant``: the reading the choice takes where it is listed, none where it is not, and
    the first of each list without."""
    from engine.deterministic.context import analysis_execution_context
    from engine.provenance import ProvenanceContext
    from tests.test_answer import _Silent, _counting_rule
    from tests.test_sql_ast import _hermetic_planner

    uploads = _uploads_of(*(sheets or (SPENT, ALLOWED)))
    links = RequestLinks({upload["name"]: tuple(upload["columns"]) for upload in uploads}, (), (), tuple(keys), ())
    _use_fake_reader()
    counting = _counting_rule(reads, more)

    def rule(name, question, state):
        if name != "reading" or not meant:
            return counting(name, question, state)
        return next(({option: 0.95, NONE: 0.02} for option, words in question["criteria"].items() if meant in str(words)), {NONE: 0.95})
    transport = _Silent(rule, silent) if silent else FakeTransport(rule)
    with scratch_database() as database, analysis_execution_context({"slug": "answer", "revision": 1}, "c_" + "0" * 32, execution_mode="verify"):
        database.link_with(lambda _tables: links)
        planner = _hermetic_planner()
        served = [_with_transport(transport, lambda: planner.serve([dict(upload) for upload in uploads], question)) for question in questions]     # noqa: B023
    asked = [(name, one["instructions"]) for body in transport.bodies for name, one in body["questions"].items()]
    return [ProvenanceContext(uploads, uploaded_count=len(uploads)).decorate_response(response) for response in served], asked


SPENT = ("Expenses", ["Day", "Category", "Amount", "Status", "Units"],
         [["2026-04-01", "Travel", 40, "Paid", 2], ["2026-04-02", "Travel", "35.10", "Pending", 1], ["2026-04-03", "Food", "0.10", "Paid", 3], ["2026-04-05", "Food", "0.20", "Paid", 1],
          ["2026-04-06", "Rent", 100, "Paid", 1], ["2026-04-07", "Misc", 3, "", 4]])
ALLOWED = ("Budget", ["Category", "Budget", "Owner"], [["Travel", 60, "Ann"], ["Food", 30, "Bo"], ["Rent", 100, "Cy"], ["Print", 20, "Di"]])
TOTAL = "total of Amount in Expenses"


def test_what_a_tabs_rows_come_to_stands_beside_the_figure_another_tab_holds() -> None:
    """"Which categories are over budget?" sets the total of one tab's rows against a cell of another: no form of the
    language holds that, and the budget the key brings to each expense was added once for every one of them (made-up
    workbooks, 2026-12-28: 11 of 34 such questions right). Read as a column of the tab of budgets the total is one figure
    of a line beside another: which lines, by how much, what share and in what order are the forms there are. Rows of a
    category with no budget count nowhere, a category nothing was spent on holds 0, cents add up to cents, and of rows a
    condition keeps the column says which. Its sheet shows it as worked out of the other tab's rows, which the contract
    adds up anew. On that form the key brings no budget to the expenses. Contrast: a total the person keeps on the sheet
    already is no column more, and the workbook's own catalog stays as it was."""
    from engine.program.closed import Rolled
    from engine.program.language import Agg, Breakdown, Col, CompareColumns, Equals, IsBlank, RowArithmetic, Show
    from engine.program.names import GT, MAX, MINUS, OVER, SUM
    from engine.program.output import read_as
    from engine.program.rolled import rolled
    from engine.program.store import RequestTables
    from tests.test_program import _answer

    _plain, linked = _people_linked([SPENT, ALLOWED], [("Expenses", "Category", "Budget", "Category")], {})
    before = [_names(linked.catalog, table.id) for table in linked.catalog.tables]
    of = lambda measure, *where: Rolled("t0", 1, "t1", measure, where)     # noqa: E731
    amount, paid = Col("t0", 2), Equals(Col("t0", 3), "paid")
    grown = rolled(linked.catalog, (of(amount), of(None), of(amount, paid), of(None, IsBlank(Col("t0", 3)))))
    assert _names(grown, "t1") == ["Category", "Budget", "Owner", TOTAL, "number of rows in Expenses", f'{TOTAL} where Status is "Paid"', "number of rows in Expenses where Status is blank"], _names(grown, "t1")
    assert [_column(grown, name, "t1")[1] for name in _names(grown, "t1")[3:]] == [[75.1, 0.3, 100.0, 0.0], [2.0, 2.0, 1.0, 0.0], [40.0, 0.3, 100.0, 0.0], [0.0, 0.0, 0.0, 0.0]]
    assert _column(linked.catalog, f"Category{ARROW}Budget")[1] == [60.0, 60.0, 30.0, 30.0, 100.0, None] and _column(grown, f"Category{ARROW}Budget")[1] == [None] * 6
    assert _column(grown, f"Category{ARROW}Owner")[0] == ["Ann", "Ann", "Bo", "Bo", "Cy", None], "a name the key brings stands on every row, added up by nothing"
    assert [_names(linked.catalog, table.id) for table in linked.catalog.tables] == before
    category, budget, spent = Col("t1", 0), Col("t1", 1), Col("t1", 3)
    over, uploads = CompareColumns(spent, GT, budget), [{"name": name, "columns": list(header), "rows": [[str(cell) for cell in row] for row in rows]} for name, header, rows in (SPENT, ALLOWED)]
    tables = RequestTables(grown)
    for program, rows in ((Show("t1", (category,), (over,)), (("Travel",),)), (Agg(MAX, spent, "t1"), ((100.0,),)), (Agg(MAX, Col("t1", 5), "t1"), ((100.0,),)),
                          (Breakdown(SUM, RowArithmetic(budget, MINUS, spent), "t1", (category,)), (("Travel", -15.1), ("Food", 29.7), ("Rent", 0.0), ("Print", 20.0))),
                          (Agg(SUM, RowArithmetic(spent, OVER, budget), "t1", (Equals(category, "rent"),)), ((1.0,),))):
        said = _answer(program, tables)
        assert sorted(tuple(round(cell, 6) if isinstance(cell, float) else cell for cell in row) for row in said) == sorted(rows), (program, said)
        record = _trail_record(grown, program)
        broken = _census_breaks(record["views"], record | {"deterministic": _owed_of(program, grown, record)}, uploads)
        assert "in Expenses" in read_as(program, grown) and not broken, (read_as(program, grown), broken)
    kept = (ALLOWED[0], [*ALLOWED[1], "Spent"], [[*row, spent] for row, spent in zip(ALLOWED[2], ("75.10", "0.30", 100, 0))])
    _plain, known = _people_linked([SPENT, kept], [("Expenses", "Category", "Budget", "Category")], {})
    assert rolled(known.catalog, (of(amount),)) is known.catalog, "her own total is that column"


def test_a_form_with_a_tabs_total_still_shows_what_the_key_brings_and_reads_none_of_it() -> None:
    """On the form of a workbook that shows a budget's expenses added up beside it, no reading of the expenses may use the
    budget the key brings each of them, or it is added once for every one. Its cells were taken off altogether: the combined
    sheet of what each budget's owner spent stood with an empty Budget column beside every expense, no line of the tab it
    shows, and "where Category → Budget is blank" kept them all (random answers of the reading model, 2026-12-30). The sheet
    shows the budgets as their tab writes them and holds to the contract; no program listed names the column. Contrast: the
    same readings of the workbook's own form are listed."""
    from engine.program.closed import Rolled
    from engine.program.decoder import Decoder
    from engine.program.language import Agg, Breakdown, Col, IsBlank, columns_of, coordinates
    from engine.program.names import COUNT, SUM
    from engine.program.rolled import rolled
    from engine.program.scoring import Reading

    _plain, linked = _people_linked([SPENT, ALLOWED], [("Expenses", "Category", "Budget", "Category")], {})
    grown = rolled(linked.catalog, (Rolled("t0", 1, "t1", Col("t0", 2)),))
    budget, owner = (Col("t0", _names(grown, "t0").index(f"Category{ARROW}{name}")) for name in ("Budget", "Owner"))
    assert set(grown.table("t0").unread) == {budget.position} and not grown.table("t1").unread and not linked.catalog.table("t0").unread

    program, uploads = Breakdown(SUM, Col("t0", 2), "t0", (owner,)), _uploads_of(SPENT, ALLOWED)
    record = _trail_record(grown, program)
    headers, rows = _sheet(record["views"][0])
    assert record["views"][0]["label"] == "combined" and [row[headers.index(("Budget", "Budget"))] for row in rows] == ["60", "60", "30", "30", "100", None], (headers, rows)
    broken = _census_breaks(record["views"], record | {"deterministic": _owed_of(program, grown, record)}, uploads)
    assert not broken, broken

    def listed(catalog, wanted):
        reading = Reading({name: 1.0 for name in coordinates(wanted, catalog.column_kind)})
        return [program for late in (False, True) for program in Decoder(catalog).enumerate(reading, k=200, late=late)[0]]
    for wanted in (Agg(COUNT, None, "t0", (IsBlank(budget),)), Agg(COUNT, None, "t0", (IsBlank(budget, filled=True),)), Breakdown(SUM, Col("t0", 2), "t0", (budget,))):
        assert wanted in listed(linked.catalog, wanted), wanted
        held = listed(grown, wanted)
        assert held and not any(budget in columns_of(program) for program in held), (wanted, held)


def test_what_another_tabs_rows_come_to_is_no_year_and_no_peer_of_the_sheets_figures() -> None:
    """What another tab's rows come to is a figure its question alone put on the sheet. Totals that all happen to be whole and
    between 1,000 and 2,999 are no years, or "more than 2,000" would keep days by them (TableIndex.year_columns); and a line's
    highest figure, or what its figures come to, is of the sheet's own, whose sets stay as they were (TableIndex.peer_sets).
    Contrasts: the sheet's own column of years is one still, and two figures of its own are a set."""
    from engine.program.closed import Rolled
    from engine.program.index import index_of
    from engine.program.language import Col
    from engine.program.rolled import rolled

    orders = ("Orders", ["Shop", "Amount", "Tips"], [["Elm", 1200, 10], ["Elm", 819, 5], ["Oak", 2021, 20], ["Ash", 900, 1], ["Ash", 600, 2]])
    shops = ("Shops", ["Shop", "Opened", "Rent", "Wages"], [["Elm", 2004, 300, 410], ["Oak", 2011, 280, 520], ["Ash", 2019, 350, 390]])
    _plain, linked = _people_linked([orders, shops], [("Orders", "Shop", "Shops", "Shop")], {})
    grown = rolled(linked.catalog, tuple(Rolled("t0", 0, "t1", Col("t0", at), ()) for at in (1, 2)))
    assert _names(grown, "t1")[4:] == ["total of Amount in Orders", "total of Tips in Orders"] and _column(grown, "total of Amount in Orders", "t1")[1] == [2019.0, 2021.0, 1500.0], _names(grown, "t1")
    before, after = index_of(linked.catalog.table("t1")), index_of(grown.table("t1"))
    assert before.year_columns == after.year_columns == (1,), (before.year_columns, after.year_columns)
    assert before.peer_sets == after.peer_sets and any({2, 3} <= set(peers) for peers in after.peer_sets), (before.peer_sets, after.peer_sets)
    assert {4, 5} <= set(after.number_columns), "and they are figures of the sheet to every other question"


def test_the_contract_adds_a_tabs_rows_up_anew() -> None:
    """A sheet whose column says it is the total of another tab's rows, or how many they are, is held to those rows: a
    figure that is another's, or of rows its condition leaves out, breaks it (tests/test_datasets.py _rolled_out). It names
    the tab, or a sheet of its lines, among what it reads: an amount no cell of the upload holds is added up from that sheet,
    where every line stands on it. A column the sheet it reads holds already was worked out there."""
    from tests.test_datasets import _rolled_out
    uploads = {name: {"name": name, "columns": list(header), "rows": [[str(cell) for cell in row] for row in rows]} for name, header, rows in (SPENT, ALLOWED)}

    def breaks(operation, *figures, beside=None, carried=()):
        headers, view = [("Budget", "Category"), ("Budget", "Budget"), ("", "worked out")], {"name": "calculated"}
        view["column_provenance"] = [{}, {}, {"kind": "derived", "column": "worked out", "inputs": ["Category"], "operation": operation}]
        return _rolled_out(view, (headers, [[row[0], str(row[1]), figure] for row, figure in zip(ALLOWED[2], figures)], 4), uploads,
                           {"Expenses": ({"Expenses": []}, ([], [], 0))} if beside is None else beside, carried)
    total, rows, whose = 'the total of Amount over the rows of "Expenses"', 'the number of the rows of "Expenses"', "whose Category is its own"
    assert breaks(f"{total} {whose}", "75.1", "0.3", "100", "0") == [] and breaks(f"{rows} {whose}", "2", "2", "1", "0") == []
    assert breaks(f'{total} {whose}, of those where Status is "Paid"', "40", "0.3", "100", "0") == breaks(f'{rows} {whose}, of those where Status is other than "Paid"', "1", "0", "0", "0") == []
    assert breaks(f'the total of Units times Amount over the rows of "Expenses" {whose}', "115.1", "0.5", "100", "0") == []
    assert breaks(f"{total} {whose}", "60", "0.3", "100", "0") and breaks(f"{total} {whose}", "75.1", "0.3", "100", None) and breaks(f'{total} {whose}, of those where Status is "Paid"', "75.1", "0.3", "100", "0")
    assert breaks(f'the total of Amount over the rows of "Orders" {whose}', "75.1", "0.3", "100", "0") and breaks(f"the total of Cost {total[19:]} {whose}", "1", "2", "3", "4")
    assert breaks(f"{total} {whose}", "75.1", "0.3", "100", "0", beside={}) and breaks(f"{total} {whose}", "60", "0.3", "100", "0", carried=[("", "worked out")]) == []
    doubled = [[row[1], str(round(2 * float(row[2]), 2))] for row in SPENT[2]]
    of_lines = lambda lines: {"calculated": ({"Expenses": []}, ([("Expenses", "Category"), ("", "Amount → USD")], lines, len(lines)))}     # noqa: E731
    dollars, figures = f'the total of Amount → USD over the rows of "Expenses" {whose}', ("150.2", "0.6", "200", "0")
    assert breaks(dollars, *figures, beside=of_lines(doubled)) == [] and breaks(dollars, "75.1", "0.3", "100", "0", beside=of_lines(doubled))
    assert breaks(dollars, *figures, beside=of_lines(doubled[:-1])) and breaks(dollars, *figures), "a sheet a line short, or none, is no source of it"


TAKINGS = ("Sales", ["Date", "Customer", "Amount"], [["2026-07-03", "Adair", "200.10"], ["2026-07-18", "Bento", "145.20"], ["2026-08-02", "Adair", 700], ["2026-10-09", "Crane", 90], ["", "Dorn", 55]])
COSTS = ("Costs", ["Paid on", "What", "Cost", "Status"], [["2026-07-01", "Rent", 250, "Paid"], ["2026-08-01", "Rent", 250, "Paid"], ["2026-08-14", "Van", 510, "Open"], ["2026-09-01", "Rent", 250, "Paid"]])
CAME = ("Deliveries", ["Day", "Material", "Bags"], [["2026-05-04", "Cement", 60], ["2026-05-06", "Sand", 40], ["2026-05-11", "CEMENT", 40], ["2026-05-12", "Lime", 12]])
WENT = ("Used", ["Site", "Item", "Bags"], [["Elm", "Cement", 75], ["Oak", "Sand", 30], ["Elm", "sand", 10], ["Oak", "Tile glue", 3]])


def _tabs_of(*sheets):
    """The catalog of a workbook of these sheets, no key between them."""
    return _people_linked(sheets, [], {})[0].catalog


def test_several_tabs_are_gathered_into_a_line_for_each_thing_or_month_they_name() -> None:
    """"What was our profit each month?" over a tab of sales and a tab of costs, "which materials have run out?" over what
    came in and what went out: no tab lists the months or the materials once, no line holds both figures and no form of the
    language sets one tab's total against another's key by key. The engine builds the small table a person would: a line for
    each month the days of either tab fall in, in time, or for each thing either names, however it writes it, and beside
    it what its rows of each tab come to, 0 where a tab has none. Every form there is then reads the two figures as two
    columns of one line. A row with no day, or that names nothing, counts nowhere. Its sheets show the lines first, then
    the figures worked out of the tabs' rows, and the contract makes both anew. The workbook's own catalog, and what its
    keys name, stay as they were."""
    from engine.program.closed import Gathered, Rolled
    from engine.program.language import Agg, Breakdown, Col, CompareColumns, Equals, Rank, RowArithmetic, Show
    from engine.program.names import AVG, COUNT, ENTITY_GROUP, GRAIN_MONTH, GRAIN_QUARTER, GRAIN_WEEK, GRAIN_YEAR, GT, HIGHEST, MINUS, SUM
    from engine.program.output import read_as
    from engine.program.rolled import GATHERED, rolled
    from engine.program.store import RequestTables
    from tests.test_program import _answer

    def holds(catalog, sides, grain, *measures):
        made = rolled(catalog, tuple(Rolled(table, key, GATHERED, measure) for table, key, measure in measures), Gathered(sides, grain))
        table = made.table(GATHERED)
        return made, [column.name for column in table.columns], [tuple(table.written[position][j] for position in range(len(table.columns))) for j in range(len(table.lines))]

    def answers(catalog, program, rows, sheets, words):
        said = _answer(program, RequestTables(catalog))
        assert [tuple(round(cell, 6) if isinstance(cell, float) else cell for cell in row) for row in said] == rows, (program, said)
        record = _trail_record(catalog, program)
        broken = _census_breaks(record["views"], record | {"deterministic": _owed_of(program, catalog, record)}, _uploads_of(*sheets))
        assert read_as(program, catalog) == words and not broken, (read_as(program, catalog), broken)
        return record["views"]

    money = _tabs_of(TAKINGS, COSTS)
    before, parents = [table.id for table in money.tables], dict(money.parents)
    days, sold, spent = (("t0", 0), ("t1", 0)), ("t0", 0, Col("t0", 2)), ("t1", 0, Col("t1", 2))
    grown, names, lines = holds(money, days, GRAIN_MONTH, sold, spent)
    assert names == ["Month", "total of Amount in Sales", "total of Cost in Costs"], names
    assert lines == [("2026-07", "345.3", "250"), ("2026-08", "700", "760"), ("2026-09", "0", "250"), ("2026-10", "90", "0")], lines
    assert [holds(money, days, grain, sold, spent)[2] for grain in (GRAIN_QUARTER, GRAIN_YEAR)] == [[("2026-Q3", "1045.3", "1260"), ("2026-Q4", "90", "0")], [("2026", "1135.3", "1260")]]
    assert holds(money, days, GRAIN_WEEK, sold, spent)[2][:3] == [("2026-06-29", "200.1", "250"), ("2026-07-13", "145.2", "0"), ("2026-07-27", "700", "250")]
    assert holds(money, days, "", sold, ("t1", 0, None))[2][:2] == [("2026-07-01", "0", "1"), ("2026-07-03", "200.1", "0")], "each day, and how many rows it has"
    assert [table.id for table in money.tables] == before and money.parents == parents == grown.parents, "nothing of the workbook's own changed, and no row of a tab reads the table by a key"
    month, came_in, went_out = Col(GATHERED, 0), Col(GATHERED, 1), Col(GATHERED, 2)
    profit, on = RowArithmetic(came_in, MINUS, went_out), 'on "Sales and Costs by month"'
    first, second, *_later = answers(grown, Breakdown(SUM, profit, GATHERED, (month,)), [("2026-07", 95.3), ("2026-08", -60.0), ("2026-09", -250.0), ("2026-10", 90.0)], (TAKINGS, COSTS), f"the total of Amount in Sales minus total of Cost in Costs for each Month {on}")
    assert first["label"] == "each month in Sales and Costs a line" and first["inputs"] == ["Sales", "Costs"] and [row[0] for row in first["rows"]] == ["2026-07", "2026-08", "2026-09", "2026-10"], first
    assert second["label"] == "calculated" and second["column_provenance"][2]["operation"] == 'the total of Cost over the rows of "Costs" whose Paid on falls in it', second
    answers(grown, Rank(entity=ENTITY_GROUP, key=month, function=SUM, measure=profit, direction=HIGHEST, table=GATHERED, count=1), [("2026-07", 95.3)], (TAKINGS, COSTS), f"the Month with the highest total of Amount in Sales minus total of Cost in Costs {on}")
    answers(grown, Agg(AVG, profit, GATHERED), [(-31.175,)], (TAKINGS, COSTS), f"the average of total of Amount in Sales minus total of Cost in Costs {on}")
    answers(grown, Agg(COUNT, None, GATHERED, (CompareColumns(went_out, GT, came_in),)), [(2,)], (TAKINGS, COSTS), f"the number of lines {on} where total of Cost in Costs is above total of Amount in Sales")

    stock = _tabs_of(CAME, WENT)
    grown, names, lines = holds(stock, (("t0", 1), ("t1", 1)), None, ("t0", 1, Col("t0", 2)), ("t1", 1, Col("t1", 2)))
    assert names == ["Material", "total of Bags in Deliveries", "total of Bags in Used"] and lines == [("Cement", "100", "75"), ("Sand", "40", "40"), ("Lime", "12", "0"), ("Tile glue", "0", "3")], (names, lines)
    thing, brought, used = Col(GATHERED, 0), Col(GATHERED, 1), Col(GATHERED, 2)
    left, on = RowArithmetic(brought, MINUS, used), 'on "Deliveries and Used by Material"'
    answers(grown, Agg(SUM, left, GATHERED, (Equals(thing, "cement"),)), [(25.0,)], (CAME, WENT), f'the total of total of Bags in Deliveries minus total of Bags in Used {on} where Material is "Cement"')
    answers(grown, Show(GATHERED, (thing,), (CompareColumns(used, GT, brought),)), [("Tile glue",)], (CAME, WENT), f"Material {on} where total of Bags in Used is above total of Bags in Deliveries")
    shown = grown.titled({"Deliveries": "Deliveries (May)", "Used": "Used up"})
    assert read_as(Agg(SUM, brought, GATHERED), shown) == 'the total of total of Bags in Deliveries (May) on "Deliveries (May) and Used up by Material"', read_as(Agg(SUM, brought, GATHERED), shown)
    assert shown.table(GATHERED).layout.said == "each Material in Deliveries (May) and Used up a line" and shown.table(GATHERED).sheets == ("Deliveries (May)", "Used up")
    # sales written in thousands, costs in full: each total stands in its own rows' unit, and the profit brings both to one
    from engine.program.answer import prepare_catalog
    from engine.program.units import in_full
    grown, _names_of, _lines = holds(money, days, GRAIN_MONTH, sold, spent)
    form = prepare_catalog(grown, scales={"t0": 3}).catalog
    assert [form.table(GATHERED).scale_of(position) for position in (1, 2)] == [3, 0], [form.table(GATHERED).scale_of(position) for position in (1, 2)]
    said = _answer(in_full(Breakdown(SUM, profit, GATHERED, (month,)), form), RequestTables(form))
    assert [round(figure, 2) for _month, figure in said] == [345050.0, 699240.0, -250.0, 90000.0], said
    dearer = Show(GATHERED, (month,), (CompareColumns(went_out, GT, came_in),))
    assert (_answer(dearer, RequestTables(form)), _answer(in_full(dearer, form), RequestTables(form))) == ((("2026-08",),), (("2026-09",),)), "760 costs more than 700 thousand only as the tabs write them"
    # contrastive: tabs that name nothing alike make no table, and one with no figure asked of it none either
    assert rolled(stock, (), Gathered((("t0", 1), ("t1", 1)))) is stock


def test_the_contract_makes_a_table_gathered_from_several_tabs_anew() -> None:
    """The sheet of a table gathered from several tabs is held to their rows (tests/test_datasets.py _gathered_out): a month
    no row falls in, a material no row names, one left out or standing twice, a column headed or badged another way, each
    breaks it, and so does a month's figure that is another month's (_rolled_out)."""
    from tests.test_datasets import _gathered_out, _rolled_out

    def breaks(sheets, by, head, lines, operation="gathered", label=None):
        tables = _uploads_of(*sheets)
        names = [table["name"] for table in tables]
        view = {"name": "rearranged", "label": label or f"each {by} in {' and '.join(names)} a line", "column_provenance": [{"kind": "derived", "column": head, "operation": operation, "inputs": names}]}
        return _gathered_out(view, ([("", head)], [[line] for line in lines], len(lines)), tables)
    months, things = ("2026-07", "2026-08", "2026-09", "2026-10"), ("Cement", "Sand", "Lime", "Tile glue")
    assert breaks((TAKINGS, COSTS), "month", "Month", months) == [] == breaks((CAME, WENT), "Material", "Material", things)
    assert breaks((TAKINGS, COSTS), "quarter", "Quarter", ("2026-Q3", "2026-Q4")) == [] == breaks((TAKINGS, COSTS), "year", "Year", ("2026",)) == breaks((TAKINGS, COSTS), "week", "Week", ("2026-06-29", "2026-07-13", "2026-07-27", "2026-08-10", "2026-08-31", "2026-10-05"))
    for lines in (months[:3], (*months, "2026-11"), (*months, "2026-07"), ("2026-07", "2026-08", "2026-09", "2026-12")):
        assert breaks((TAKINGS, COSTS), "month", "Month", lines), lines
    for lines in (things[:3], (*things, "Gravel"), (*things, "cement"), ("Cement", "Sand", "Tile glue")):
        assert breaks((CAME, WENT), "Material", "Material", lines), lines
    assert breaks((TAKINGS, COSTS), "month", "Month", months, operation="tab") and breaks((TAKINGS, COSTS), "month", "When", months) and breaks((TAKINGS, COSTS), "month", "Month", months, label="each month in Sales a line")
    uploads = {table["name"]: table for table in _uploads_of(TAKINGS, COSTS)}

    def added(*figures):
        view = {"name": "calculated", "column_provenance": [{}, {"kind": "derived", "column": "worked out", "inputs": ["Month"], "operation": 'the total of Cost over the rows of "Costs" whose Paid on falls in it, of those where Status is "Paid"'}]}
        return _rolled_out(view, ([("", "Month"), ("", "worked out")], [[month, figure] for month, figure in zip(months, figures)], 4), uploads, {"Costs": ({"Costs": []}, ([], [], 0))})
    assert added("250", "250", "250", "0") == [] and added("250", "760", "250", "0") and added("250", "250", "0", "250")
    # an upload whose days are written in figures with the year last, the month first or the day first as its own cells show
    for turned in (False, True):
        def figures(day: str) -> str:
            year, month, own = day.split("-")
            return f"{int(own)}/{int(month)}/{year}" if turned else f"{int(month)}/{int(own)}/{year}"
        sheets = [(name, header, [[figures(cell) if re.fullmatch(r"\d{4}-\d\d-\d\d", str(cell)) else cell for cell in row] for row in rows]) for name, header, rows in (TAKINGS, COSTS)]
        assert breaks(sheets, "month", "Month", months) == [] and breaks(sheets, "month", "Month", months[:3]), (turned, breaks(sheets, "month", "Month", months))


def test_the_gathered_call_offers_what_several_tabs_name() -> None:
    """Asked of a workbook two of whose tabs hold days, or the same things, whether its question needs a line for each and
    what of each tab beside it (closed.gathered_record): the things by a few of their names, the months and other periods
    where two tabs hold days, and of each tab how many rows or what a column adds up to. The likeliest beside none makes
    the table where the question needs a figure of two tabs, of the date that counts where a tab holds several. A tab that
    lists the things once is the table itself: the others' figures stand on it by their keys. Contrast: tabs that name
    nothing alike and hold no two columns of days are asked nothing, nor is the one tab, and a tab of budgets and the
    expenses that name it are the rolled call's."""
    from engine.program.closed import Gathered, gathered_called, gathered_record

    state, questions, keys = gathered_record("What was our profit each month?", _tabs_of(TAKINGS, COSTS))
    assert list(state["tabs"]) == ["Sales", "Costs"] and list(questions) == ["gathered_each", "gathered_00", "gathered_01"], (state, list(questions))
    assert [option for option in questions["gathered_each"]["criteria"]] == ["m", "q", "y", "w", "d", NONE] and questions["gathered_each"]["criteria"]["m"] == "each month", questions["gathered_each"]["criteria"]
    assert list(questions["gathered_01"]["criteria"].values())[:2] == ["of each, how many rows of 'Costs' it has", "what 'Cost' of its rows of 'Costs' adds up to"], questions["gathered_01"]
    figures = {"gathered_00": {"c00": 0.95, NONE: 0.03}, "gathered_01": {"c00": 0.9, "n": 0.02, NONE: 0.06}}
    needed, called = gathered_called(keys, {"gathered_each": {"m": 0.97, NONE: 0.01}, **figures})
    assert (needed.sides, needed.grain) == ((("t0", 0), ("t1", 0)), "year_month") and [(key, column.position) for key, _option, column in called] == [(("t0", 0), 2), (("t1", 0), 2)], (needed, called)
    assert gathered_called(keys, {"gathered_each": {"m": 0.3, NONE: 0.6}, **figures}) is None and gathered_called(keys, {}) is None
    assert gathered_called(keys, {"gathered_each": {"m": 0.97, NONE: 0.01}, **figures, "gathered_01": {NONE: 0.98}}) is None, "one tab says it alone"
    for at, near in (("gathered_00", 0.47), ("gathered_01", 0.2)):
        needed, called = gathered_called(keys, {"gathered_each": {"m": 0.97, NONE: 0.01}, **figures, at: {"c00": near, "n": 0.03, NONE: 0.5}})
        assert needed.sides == (("t0", 0), ("t1", 0)) and [(key, column.position) for key, _option, column in called] == [(("t0", 0), 2), (("t1", 0), 2)], (at, "a table the question needs takes two tabs' figures", needed, called)
    assert gathered_called(keys, {"gathered_each": {"m": 0.97, NONE: 0.01}, **{at: {"c00": 0.4, NONE: 0.5} for at in figures}}) is None, "and no figure of either tab held over none asks for none"

    _state, questions, keys = gathered_record("How much is left of each?", _tabs_of(CAME, WENT))
    assert questions["gathered_each"]["criteria"]["t00"] == "each Material (Cement, Sand, Lime, ...), which 'Deliveries' and 'Used' name" and list(questions["gathered_each"]["criteria"]) == ["t00", NONE], questions["gathered_each"]
    needed, called = gathered_called(keys, {"gathered_each": {"t00": 0.9, NONE: 0.05}, **figures})
    assert needed == Gathered((("t0", 1), ("t1", 1))) and [key for key, _option, _column in called] == [("t0", 1), ("t1", 1)], (needed, called)

    twice = ("Costs", ["Ordered", "Paid on", "Cost"], [["2026-06-28", "2026-07-01", 250], ["2026-07-30", "2026-08-01", 250]])
    _state, questions, keys = gathered_record("What was our profit each month?", _tabs_of(TAKINGS, twice))
    assert questions["when_01"]["criteria"] == {"d00": "Ordered", "d01": "Paid on"}, questions.get("when_01")
    needed, _called = gathered_called(keys, {"gathered_each": {"m": 0.97, NONE: 0.01}, **figures, "when_01": {"d00": 0.1, "d01": 0.88}})
    assert needed.sides == (("t0", 0), ("t1", 1)), needed

    people, orders, paid = ("Clients", ["Client", "Town"], [["Adair", "Bath"], ["Bento", "York"], ["Crane", "Hull"]]), ("Orders", ["Client", "Total"], [["Adair", 10], ["Adair", 20], ["Bento", 5]]), ("Payments", ["Client", "Paid"], [["Adair", 10], ["Bento", 1], ["Bento", 4]])
    _plain, linked = _people_linked([people, orders, paid], [("Orders", "Client", "Clients", "Client"), ("Payments", "Client", "Clients", "Client")], {})
    _state, questions, keys = gathered_record("Who still owes us money?", linked.catalog)
    needed, called = gathered_called(keys, {"gathered_each": {"t00": 0.9, NONE: 0.05}, **figures})
    assert needed.lists == ("t0", 0) and [key for key, _option, _column in called] == [("t1", 0), ("t2", 0)], (needed, called)

    beside = ("Fair", ["Date", "Taken"], [["2026-07-03", 20], ["2026-08-02", 30], ["", ""], ["", ""], ["Date", "Spent"], ["2026-07-01", 5], ["2026-08-01", 7]])
    assert len(_tabs_of(beside).tables) == 2, "two tables of one tab, told alike by its name"
    for sheets, links in (((TAKINGS, ("Staff", ["Name", "Role"], [["Eva", "Cook"], ["Finn", "Host"]])), []), ((TAKINGS,), []), ((beside,), []), ((SPENT, ALLOWED), [("Expenses", "Category", "Budget", "Category")])):
        assert gathered_record("What was our profit each month?", _people_linked(list(sheets), links, {})[1 if links else 0].catalog) == ({}, {}, {}), [sheet[0] for sheet in sheets]


def test_a_question_of_each_month_of_two_tabs_is_answered_off_the_table_it_needs() -> None:
    """The whole path: whether a question needs a line for each month of both tabs is asked before it is read, with what of
    each tab, and which rows count; it is read over the table so made, and its sheets show the months, each tab's total
    worked out of its rows, and the answer. Contrast: where the call holds it needs none, or goes unanswered, the
    workbook is read as it is."""
    from tests.test_answer import _option as option_of
    figure = lambda column: lambda asked: {option_of(asked, f"what '{column}' of its rows"): 0.95, NONE: 0.02}     # noqa: E731
    added = {"gathered_each": lambda asked: {"m": 0.96, NONE: 0.02}, "gathered_00": figure("Amount"), "gathered_01": figure("Cost")}
    reads = {"form": "agg", "aggregate": "max", "measure": "total of Cost in Costs"}
    question = "What is the most any month cost us, beside what it brought in?"
    [response], asked = _asked_of_two_tabs([question], reads, added, sheets=(TAKINGS, COSTS), keys=())
    assert response["error"] is None and response["result"]["rows"] == [[760]] and response["read_as"] == 'the highest of total of Cost in Costs on "Sales and Costs by month"', (response["error"], response["result"], response["read_as"])
    labels = [view["label"] for view in response["views"]]
    assert labels[:2] == ["each month in Sales and Costs a line", "calculated"], labels
    assert [row[:2] for row in response["views"][1]["rows"]] == [["2026-07", "250"], ["2026-08", "760"], ["2026-09", "250"], ["2026-10", "0"]], response["views"][1]["rows"]     # the column the answer reads
    assert any("Costs" in words and "Open" in words for name, words in asked if name.startswith("only_")), [words for name, words in asked if name.startswith("only_")]
    plain = {"form": "agg", "aggregate": "max", "measure": "Cost"}
    [own], asked = _asked_of_two_tabs(["What is the highest cost?"], plain, {}, sheets=(TAKINGS, COSTS), keys=())
    assert own["result"]["rows"] == [[510]] and not any(view["op"] == "arrange" for view in own["views"]) and not any(name.startswith("only_") for name, _words in asked), own["read_as"]
    [without], _asked = _asked_of_two_tabs(["What is the highest cost?"], plain, {}, silent="gathered_", sheets=(TAKINGS, COSTS), keys=())
    assert without["error"] is None and without["result"]["rows"] == [[510]]


def test_a_question_that_needs_a_tabs_total_is_answered_off_a_sheet_that_shows_it() -> None:
    """The whole path: which figure of the expenses a question needs for each budget is asked before it is read, and where
    one is, which of the expenses count; the answer's sheet shows the total beside the budget, worked out of the other
    tab's rows. A question both calls answer so for one status alone is read with that one column more. Contrast: a
    question that needs no such total reads the workbook as it is, asked nothing further, and where the API leaves the
    call unanswered the question is answered without."""
    from tests.test_answer import _option as option_of
    added = {"rolled_00": lambda asked: {option_of(asked, "what 'Amount' of its rows"): 0.95, NONE: 0.02}}
    reads = {"form": "agg", "aggregate": "max", "measure": f"{TOTAL}, a number"}
    question = "What is the most we have spent against any one budget?"
    [response], asked = _asked_of_two_tabs([question], {**reads, "measure": TOTAL}, added)
    assert response["error"] is None and response["result"]["rows"] == [[100]], (response["error"], response["result"], response["read_as"])
    assert response["read_as"] == f'the highest of {TOTAL} on "Budget"', response["read_as"]
    worked = next(view for view in response["views"] if view["label"] == "calculated")
    assert [row[-1] for row in worked["rows"]] == ["75.1", "0.3", "100", "0"] and worked["column_provenance"][-1]["inputs"] == ["Category"], worked
    assert worked["column_provenance"][-1]["operation"] == 'the total of Amount over the rows of "Expenses" whose Category is its own'
    only = [words for name, words in asked if name.startswith("only_")]
    assert len(only) == 3 and any("Pending" in words for words in only) and any("blank" in words for words in only), only
    # one status left out: the column says so
    left = {**added, **{f"only_{at:02d}": lambda asked: {"y": 0.95, NONE: 0.02} if "Pending" in asked["instructions"] or "blank" in asked["instructions"] else {NONE: 0.97} for at in range(3)}}
    [kept], _asked = _asked_of_two_tabs(["What is the most we have paid against any one budget?"], {**reads, "measure": f'{TOTAL} where Status is "Paid"'}, left)
    assert kept["read_as"] == f'the highest of {TOTAL} where Status is "Paid" on "Budget"' and kept["result"]["rows"] == [[100]], (kept["read_as"], kept["result"])
    # contrastive: nothing of the kind needed, and no answer to the question
    plain = {"form": "agg", "aggregate": "max", "measure": "Budget"}
    [own], asked = _asked_of_two_tabs(["What is the highest budget?"], plain, {})
    assert own["result"]["rows"] == [[100]] and "calculated" not in [view["label"] for view in own["views"]] and not any(name.startswith("only_") for name, _words in asked)
    assert sum(name.startswith("rolled_") for name, _words in asked) == 1, "one question a key"
    [without], _asked = _asked_of_two_tabs(["What is the highest budget?"], plain, {}, silent="rolled_")
    assert without["error"] is None and without["result"]["rows"] == own["result"]["rows"]


def test_what_another_tabs_rows_come_to_is_added_up_in_the_currency_a_question_wants() -> None:
    """"What is left of each budget in euros?" over budgets in euros and expenses in dollars took 2,430 dollars from 3,000
    euros and was refused; where the expenses' lines name several currencies no total of them was offered at all, for they do
    not add (made-up currency questions, 2026-12-29). Where the question surely wants a currency, what another tab's rows come
    to is added up of the amounts as they are read in it, each at its own rate, a quantity times a price too, and so on a
    table gathered from several tabs. The other tab's sheets stand first, its rates and its amounts, and the sheet that shows
    the total names the last of them among what it reads; the contract adds the total up from it, and refuses the sheets where
    it is named nowhere, where a total is not its rows', and where the rates are left out. Contrast: where the question only
    may want the currency, and where it names none, the figures are the sheet's own, and lines of two currencies are not added;
    a total of a tab's own column names that tab and shows no other sheet. Negative: how many rows there are is a number
    whatever they are in."""
    from copy import deepcopy

    from engine.currency_intent import CURRENCY_OWN
    from engine.deterministic.context import analysis_execution_context
    from engine.program.closed import Gathered, Rolled, gathered_record, rolled_record
    from engine.program.language import Agg, Breakdown, Col, Equals, RowArithmetic, with_columns
    from engine.program.lowering import owed
    from engine.program.names import GRAIN_MONTH, MAX, MINUS, SUM, TIMES
    from engine.program.rolled import GATHERED, adds_currencies, rolled
    from tests.test_answer import _counting_rule
    from tests.test_datasets import CHECKED, sheet_contract
    from tests.test_sql_ast import _hermetic_planner
    orders = {**ORDERS, "columns": [*ORDERS["columns"], "Units"], "rows": [["Ann", "Paris", "100", "EUR", "1"], ["Ann", "Tokyo", "2000", "JPY", "2"], ["Bob", "Lyon", "50", "EUR", "1"], ["Bob", "Lyon", "30", "EUR", "3"], ["Cy", "Osaka", "3000", "JPY", "1"]]}
    customers = {"name": "customers", "columns": ["Customer", "Limit"], "rows": [["Ann", "90"], ["Bob", "400"], ["Cy", "25"]]}
    links = RequestLinks({"orders": tuple(orders["columns"]), "customers": tuple(customers["columns"])}, (PLACE,), (), (KEY,), (MONEY,))
    plain, put = (_connected(target, orders=orders, customers=customers, links=links, said={Col("t0", 2): CURRENCY_OWN} if target else None, days={} if target else None)[3].catalog for target in (None, "USD"))
    amounts, own = put.amounts_put(), Col("t0", 2)
    dollars = Col("t0", _names(put).index(f"Amount{ARROW}USD"))
    assert amounts == {own: dollars} and plain.amounts_put() == {}, amounts
    worth = RowArithmetic(Col("t0", 4), TIMES, own)
    assert with_columns(worth, amounts) == RowArithmetic(Col("t0", 4), TIMES, dollars) and with_columns(worth, {}) == worth and with_columns(None, amounts) is None

    # what is offered: the figure by the name its sheet gives it, of the amounts in the currency where the question surely wants one
    for wants in ({}, amounts):
        _state, questions, keys = rolled_record("What has each customer ordered?", put, wants)
        told = {option: words for name, one in questions.items() if name.startswith("rolled_") for option, words in one["criteria"].items()}
        assert len(questions) == 1 and not any(ARROW in words for words in told.values()), questions
        held = {words: keys["rolled_00"][1].get(option) for option, words in told.items() if option != NONE}
        assert [column for words, column in held.items() if "'Amount'" in words] == [dollars if wants else own], held
        assert [column for words, column in held.items() if "how many rows" in words] == [None], held

    assert adds_currencies(put, (("t0", 0), "c00", own)) and not adds_currencies(put, (("t0", 0), "c00", dollars)), "Ann's euros and yen add up to a total in dollars alone"

    def contract(catalog, program, tables, views=None):
        """(the sheets of ``program``, what the contract says of them, or of ``views``)"""
        views = _trail_record(catalog, program)["views"] if views is None else views
        CHECKED.clear()
        return views, sheet_contract({"views": views, "result": {"rows": deepcopy(views[-1]["rows"])}, "deterministic": {"owed": owed(program, catalog)}}, tables)

    # each customer's orders in dollars, beside the customer; at their quantities; and those in euros alone, off the sheet as it is
    asked = lambda measure, *where: rolled(put, (Rolled("t0", 0, "t1", measure, where),))     # noqa: E731
    for catalog, head, figures in ((asked(dollars), f"total of Amount{ARROW}USD in orders", ["123.4", "88", "20.1"]), (asked(with_columns(worth, amounts)), f"total of Units times Amount{ARROW}USD in orders", ["136.8", "154", "20.1"])):
        program = Agg(MAX, Col("t1", 2), "t1")
        assert _names(catalog, "t1")[-1] == head and catalog.table("t1").columns[-1].rows_of == "t0", _names(catalog, "t1")
        views, broken = contract(catalog, program, [orders, customers])
        assert [view["label"] for view in views[:3]] == ["look up the exchange rate to USD on Currency", "calculated", "calculated 2"] and not broken, (views, broken)
        rates, converted, totals = views[:3]
        assert rates["inputs"] == ["orders"] and converted["inputs"] == [rates["name"]] and totals["inputs"] == ["customers", converted["name"]], [view["inputs"] for view in views]
        assert [row[-1] for row in totals["rows"]] == figures and CHECKED["totals of another tab worked out from its rows"] == 1, totals["rows"]
        assert {"rates", "calculated"} <= set(owed(program, catalog)["stages"]), "the reading owes the rates"
        for damage in ("not named", "another's figure", "no rates"):
            shown = deepcopy(views)
            if damage == "not named":
                shown[2]["inputs"] = ["customers"]
            elif damage == "another's figure":
                shown[2]["rows"][1][-1] = "90"
            else:
                shown = shown[2:]
                shown[0]["inputs"] = ["customers", "orders"]
            assert contract(catalog, program, [orders, customers], shown)[1], damage
    for catalog, figures in ((asked(own, Equals(Col("t0", 3), "eur")), ["100", "80", "0"]), (asked(None), ["2", "2", "1"])):
        views, broken = contract(catalog, Agg(MAX, Col("t1", 2), "t1"), [orders, customers])
        assert [view["label"] for view in views[:-1]] == ["calculated"] and views[0]["inputs"] == ["customers", "orders"] and not broken, (views, broken)
        assert [row[-1] for row in views[0]["rows"]] == figures, views[0]["rows"]

    # a line for each month of two tabs, one in euros and one in yen, and what is left of the one after the other in dollars
    sales = {"name": "sales", "columns": ["Sold on", "Amount"], "rows": [["2026-08-03", "100"], ["2026-08-20", "50"], ["2026-09-01", "30"]]}
    costs = {"name": "costs", "columns": ["Paid on", "Cost"], "rows": [["2026-08-04", "2000"], ["2026-09-02", "6000"]]}
    apart = RequestLinks({"sales": tuple(sales["columns"]), "costs": tuple(costs["columns"])}, (), (), (), tuple(MoneyLink(name, None, 0, (1,), ("rate_to_gbp", "rate_to_usd"), AS_OF) for name in ("sales", "costs")))
    both = _connected("USD", orders=sales, customers=costs, links=apart, said={Col("t0", 1): "EUR", Col("t1", 1): "JPY"}, days={"t0": None, "t1": None})[3].catalog
    in_dollars = both.amounts_put()
    assert {column.table for column in in_dollars.values()} == {"t0", "t1"}, in_dollars
    for wants in ({}, in_dollars):
        _state, asked_of, options = gathered_record("What was left each month, in dollars?", both, wants)
        added = {table: column for name, held in options.items() if name.startswith("gathered_0") for table, column, _option in held.values() if column is not None}
        assert added == {table: wants.get(Col(table, 1), Col(table, 1)) for table in ("t0", "t1")} and not any(ARROW in words for one in asked_of.values() for words in one["criteria"].values()), (added, asked_of)
    needed = Gathered((("t0", 0), ("t1", 0)), GRAIN_MONTH)
    months = rolled(both, tuple(Rolled(table, 0, GATHERED, in_dollars[Col(table, 1)]) for table in ("t0", "t1")), needed)
    program = Breakdown(SUM, RowArithmetic(Col(GATHERED, 1), MINUS, Col(GATHERED, 2)), GATHERED, (Col(GATHERED, 0),))
    views, broken = contract(months, program, [sales, costs])
    assert not broken and [(view["label"], view["inputs"]) for view in views[:7]] == [
        ("each month in sales and costs a line", ["sales", "costs"]), ("look up the exchange rate to USD on Amount", ["sales"]), ("calculated", ["t_rates"]), ("look up the exchange rate to USD on Cost", ["costs"]),
        ("calculated 2", ["t_rates_2"]), ("calculated 3", ["t_rearranged", "t_calculated", "t_calculated_2"]), ("calculated 4", ["t_calculated_3"])], (broken, [(view["label"], view["inputs"]) for view in views])
    assert views[5]["rows"] == [["2026-08", "165", "13.4"], ["2026-09", "33", "40.2"]] and views[-1]["rows"] == [["2026-08", "151.6"], ["2026-09", "-7.2"]], (views[5]["rows"], views[-1]["rows"])

    def served(question, reads, wanted, figure="what 'Amount' of its rows"):
        rule = _counting_rule(reads, {"convert": lambda asked: {_option(asked, "USD"): wanted, NONE: 1.0 - wanted}, "m00": lambda _asked: {CURRENCY_OWN: 0.9},
                                      "rolled_00": lambda asked: {_option(asked, figure): 0.95, NONE: 0.02} if _option(asked, figure) else {NONE: 0.97}})
        _use_fake_reader()
        with scratch_database() as database, analysis_execution_context({"slug": "answer", "revision": 1}, "c_" + "0" * 32, execution_mode="verify"):
            _knowledgebase(database)
            database.link_with(lambda _tables: links)
            planner = _hermetic_planner()
            return _with_transport(FakeTransport(rule), lambda: planner.serve([dict(orders), dict(customers)], question))
    total = f"total of Amount{ARROW}USD in orders"
    question, reads = "What is the most any customer has ordered, in US dollars?", {"form": "agg", "aggregate": "max", "answer_type": "number", "measure": total}
    response = served(question, reads, 0.95)
    assert response["error"] is None and response["result"]["rows"] == [["123.4"]] and response["read_as"] == f'the highest of {total} on "customers"', (response["error"], response["result"], response["read_as"])
    assert sheet_contract(response, [orders, customers]) == [] and [view["label"] for view in response["views"]] == ["look up the exchange rate to USD on Currency", "calculated", "calculated 2", "highest"], response["views"]
    unsure = served(question, reads, 0.3)
    assert "in orders" not in unsure["read_as"] and not any("in orders" in str(badge) for view in unsure["views"] for badge in view.get("column_provenance") or ()), unsure["read_as"]
    print("  PASS  what another tab's rows come to is added up in the currency a question wants")


def test_no_figure_of_a_tabs_rows_adds_two_currencies_up() -> None:
    """What a tab's rows come to for each client, or for each product several tabs name, stood beside the question as a bare
    sum over dollars, rupees and euros, and the sheet was then read to hold less than it does: "which product brings in
    the most money", right and very likely correct until then, was very likely wrong (a workbook of subscriptions,
    2026-12-29). No such figure is offered where the rows of one thing name two currencies (rolled.adds_currencies), and no
    table is gathered for one. Contrastive: clients who each pay in one currency, how many rows there are, and a figure that
    is no money or states its currency are offered as ever."""
    from engine.program.closed import ROLLED_ROWS, gathered_called, gathered_record
    from engine.program.language import Col
    from engine.program.rolled import adds_currencies, gathered
    from tests.test_answer import _option as option_of
    billed = lambda last: ("Invoices", ["Invoice", "Client", "Amount", "Hours", "Currency", "Amount (USD)"],     # noqa: E731
                           [["I-1", "Arlo", 1240, 10, "EUR", 1326], ["I-2", "Bexa", 980, 8, "USD", 980], ["I-3", "Arlo", 310, 3, "EUR", 331], ["I-4", "Dunn", 275, 2, "GBP", 351], ["I-5", "Bexa", 420, 4, last, 420]])
    clients = ("Clients", ["Client", "City", "Credit"], [["Arlo", "Porto", 900], ["Bexa", "Boston", 700], ["Dunn", "Leith", 400], ["Edda", "Oslo", 100]])
    key = KeyLink("Invoices", "Client", 1, "Clients", "Client", 0)
    for last, adds in (("EUR", True), ("USD", False)):
        catalog = _people_linked([billed(last), clients], [("Invoices", "Client", "Clients", "Client")], {})[1].catalog
        table = catalog.tables[0]
        column = lambda header: Col(table.id, next(at for at, held in enumerate(table.columns) if held.name == header))     # noqa: B023, E731
        of = (table.id, column("Client").position)
        assert adds_currencies(catalog, (of, "c00", column("Amount"))) is adds and not adds_currencies(catalog, (of, ROLLED_ROWS, None)) and not adds_currencies(catalog, (of, "c02", column("Amount (USD)"))), last
        assert adds_currencies(catalog, (of, "c01", column("Hours"))) is adds
        table.tallies = frozenset({column("Hours").position})
        table.__dict__.pop("index", None)
        assert not adds_currencies(catalog, (of, "c01", column("Hours"))), "hours are hours"
        figure = {"rolled_00": lambda asked: {option_of(asked, "what 'Amount' of its rows"): 0.95, NONE: 0.02}}
        reads = {"form": "agg", "aggregate": "max", "measure": "total of Amount in Invoices"}
        [response], _asked = _asked_of_two_tabs(["What is the most any one client was billed?"], reads, figure, sheets=(billed(last), clients), keys=(key,))
        assert ("total of Amount in Invoices" in str(response["read_as"])) is not adds, (last, response["read_as"])
        assert adds or response["result"]["rows"] == [[1550]], response["result"]
    # a line for each product two tabs name
    online = ("Online", ["Product", "Took", "Currency"], [["Mug", 40, "EUR"], ["Pot", 90, "USD"], ["Mug", 55, "USD"], ["Tray", 30, "EUR"]])
    shop = ("Shop", ["Item", "Sold for"], [["Mug", 12], ["Pot", 18], ["Pot", 20], ["Tray", 9]])
    for sheet, adds in ((online, True), (("Online", online[1], [[*row[:2], "USD" if row[0] == "Mug" else row[2]] for row in online[2]]), False)):
        catalog = _tabs_of(sheet, shop)
        _state, questions, keys = gathered_record("What did each product bring in?", catalog)
        assert "Product" in questions["gathered_each"]["criteria"]["t00"], questions["gathered_each"]
        needed, called = gathered_called(keys, {"gathered_each": {"t00": 0.95, NONE: 0.02}, "gathered_00": {"c00": 0.95, NONE: 0.02}, "gathered_01": {"c00": 0.95, NONE: 0.02}})
        assert [adds_currencies(gathered(catalog, needed), figure) for figure in called] == [adds, False], (sheet[2], called)


def test_a_figure_of_the_things_whose_rows_come_to_more_than_a_number_is_read_off_their_own_tab() -> None:
    """"What is the average fee of the courses that sold more than 5 places?" keeps the courses by what their bookings come
    to in all and asks for a figure the course itself holds: over the bookings it was the average of the fees of the
    bookings of more than 5 places, 140 where it is 115 (made-up sheets, 2026-12-29). The total is a column of the courses,
    which the question keeps its lines by as by any of theirs, and so is the number of a course's bookings; the call says
    that such a question needs it, and that one asking only whether there is any booking does not. Each course is one line
    of its own tab, so whether it is read once or again for every booking is not asked."""
    from tests.test_answer import OVER, _compared
    from tests.test_answer import _option as option_of
    from tests.test_datasets import sheet_contract
    courses = ("Courses", ["Course", "Fee", "Seats"], [["Pottery", 90, 8], ["Fencing", 140, 12], ["Latin", 60, 20], ["Chess", 30, 16]])
    bookings = ("Bookings", ["Booked on", "Course", "Places"], [["2026-02-01", "Pottery", 4], ["2026-02-03", "Latin", 2], ["2026-02-03", "Fencing", 6], ["2026-02-07", "Pottery", 3], ["2026-02-09", "Latin", 1]])
    keys = (KeyLink("Bookings", "Course", 1, "Courses", "Course", 0),)
    for question, needs, column, figure in (("What is the average fee of the courses that sold more than 5 places?", "what 'Places' of its rows", "total of Places in Bookings", 115),
                                            ("What is the average fee of the courses with more than 1 booking?", "how many rows", "number of rows in Bookings", 75)):
        number = "5" if "5" in question else "1"
        reads = {"form": "agg", "aggregate": "avg", "measure": "t0.1: Fee", "filter": column, "comparison": ">"}
        added = {"rolled_00": lambda asked, needs=needs: {option_of(asked, needs): 0.95, NONE: 0.02}, **_compared({number: OVER})}
        [response], asked = _asked_of_two_tabs([question], reads, added, sheets=(courses, bookings), keys=keys)
        assert response["error"] is None and [float(cell) for row in response["result"]["rows"] for cell in row] == [figure], (response["error"], response["result"], response["read_as"])
        assert response["read_as"] == f'the average of Fee on "Courses" where {column} is above {number}', response["read_as"]
        assert sheet_contract(response, _uploads_of(courses, bookings)) == [], response["views"]
        said = next(words for name, words in asked if name == "rolled_00")
        assert "come to more, or to less, than a number" in said and "only whether there is any" in said, said
        assert not [name for name, _words in asked if name.startswith("once_")], asked
    print("  PASS  a figure of the things whose rows come to more than a number is read off their own tab")


def test_a_figure_every_single_row_is_worked_out_with_stays_on_the_rows_that_are_added_up() -> None:
    """"total commission amount for card payments" over the payments and each instrument's rate, 9.28, was held to need what an
    instrument's payments come to; on that form of the workbook the rates were taken off the payments, whose own numbers were
    then taken for rates: 9.20 (a sheet of the home page, live from 06:38 to 07:04 UTC on 2026-12-30). So is a sale below its
    list price, a month under the monthly target, a claim less its excess: no total of a thing's rows says any of it. Which
    figure every single row needs is asked by itself, beside the calls that follow the rolled one, and only where that one
    names a figure (closed.rolled_line_record); the figure named stays on the rows, and the answer's sheets hold to the
    contract. By hand: 3.48 + 2.40 + 1.36 + 5.80 + 2.55 of commission; 5 + 12.50 + 7 + 4 below the list prices; Ann in
    February and April and Bo in January. Contrast: where a figure is needed once beside what the rows come to, or not at
    all, none of it is read on them, as before."""
    from tests.test_answer import _option as option_of
    from tests.test_datasets import sheet_contract
    payments = ("payments", ["transaction_id", "payment_instrument", "currency", "amount"], [[1, "card", "USD", 120], [2, "bank transfer", "USD", 300], [3, "digital wallet", "USD", 80], [4, "card", "USD", 200], [5, "digital wallet", "USD", 150]])
    rates = ("commission_rates", ["payment_instrument", "commission_percent"], [["card", 2.9], ["bank transfer", 0.8], ["digital wallet", 1.7]])
    sales = ("Sales", ["Sale", "Product", "Sold for"], [["S-1", "Kettle", 30], ["S-2", "Lamp", 47.5], ["S-3", "Kettle", 28], ["S-4", "Lamp", 56], ["S-5", "Kettle", 35]])
    goods = ("Products", ["Product", "List price"], [["Kettle", 35], ["Lamp", 60]])
    months = ("Results", ["Month", "Rep", "Sold"], [["January", "Ann", 52], ["February", "Ann", 46], ["March", "Ann", 59], ["April", "Ann", 48], ["January", "Bo", 39], ["February", "Bo", 44]])
    reps = ("Reps", ["Rep", "Monthly target"], [["Ann", 50], ["Bo", 40]])
    both = lambda one, other: [(one, 0.46), (other, 0.44)]     # noqa: E731
    rate, listed, target = f"payment_instrument {ARROW.strip()} commission_percent", f"Product {ARROW.strip()} List price", f"Rep {ARROW.strip()} Monthly target"
    for sheets, key, question, reads, added, needed, words, answer in (
            ((payments, rates), KeyLink("payments", "payment_instrument", 1, "commission_rates", "payment_instrument", 0), "How much commission do the payments come to?",
             {"form": "agg", "aggregate": "sum", "measure": both(rate, "t0.3: amount"), "row_formula": "a × b ÷ 100"}, "what 'amount'", "commission_percent", f'the total of {rate} % of amount on "payments"', [["15.59"]]),
            ((sales, goods), KeyLink("Sales", "Product", 1, "Products", "Product", 0), "How much did we give away below the list price in all?",
             {"form": "agg", "aggregate": "sum", "measure": both(listed, "t0.2: Sold for"), "row_formula": "a − b"}, "what 'Sold for'", "List price", f'the total of {listed} minus Sold for on "Sales"', [["28.5"]]),
            ((months, reps), KeyLink("Results", "Rep", 1, "Reps", "Rep", 0), "How many times was a monthly target missed?",
             {"form": "agg", "aggregate": "count", "filter": both("t0.2: Sold", target), "pair_first": "t0.2: Sold", "pair_second": target, "comparison": "<"}, "what 'Sold'", "Monthly target", f'the number of lines on "Results" where Sold is below {target}', [["3"]])):
        rolled_so = {"rolled_00": lambda asked, added=added: {option_of(asked, added): 0.95, NONE: 0.02}}
        [response], asked = _asked_of_two_tabs([question], reads, {**rolled_so, "brought_00": lambda asked, needed=needed: {option_of(asked, needed): 0.93, NONE: 0.04}}, sheets=sheets, keys=(key,), meant=words)
        assert response["error"] is None and [[str(cell) for cell in row] for row in response["result"]["rows"]] == answer, (question, response["error"], response["result"], response["read_as"])
        assert response["read_as"] == words and sheet_contract(response, _uploads_of(*sheets)) == [], (response["read_as"], response["views"])
        held = [instructions for name, instructions in asked if name.startswith("brought_")]
        assert len(held) == 1 and f"every single row of '{sheets[0][0]}'" in held[0], held
        # needed once beside what the rows come to, or not at all: no reading of the rows holds it, and it is not asked where no figure of the rows is needed
        [without], _asked = _asked_of_two_tabs([question], reads, rolled_so, sheets=sheets, keys=(key,), meant=words)
        assert without["read_as"] != words and ARROW.strip() not in without["read_as"], (question, without["read_as"])
        [plain], asked = _asked_of_two_tabs([question], reads, {}, sheets=sheets, keys=(key,), meant=words)
        assert [[str(cell) for cell in row] for row in plain["result"]["rows"]] == answer and not any(name.startswith("brought_") for name, _words in asked), plain["read_as"]
    print("  PASS  a figure every single row is worked out with stays on the rows that are added up")


def test_which_figure_every_single_row_needs_is_read_key_by_key() -> None:
    """Of a price and its discount every single row may need both: the likeliest figure stays on the rows and so does one
    nearly as likely, none that is less likely than none; an amount stays with the column that holds it in the currency the
    question wants, and is one option (closed.rolled_line_record, rolled_lines). The options are the figures the key brings, by
    the names their own tab gives them, no text of it; a key that brings none, or whose rows need no total, is not asked."""
    from engine.program.closed import ROLLED_ROWS, Rolled, brought_figures, rolled_columns, rolled_line_record, rolled_lines
    from engine.program.language import Col
    from engine.program.rolled import rolled
    orders = ("Orders", ["Order", "Product", "Units"], [["O-1", "Mug", 2], ["O-2", "Pot", 1], ["O-3", "Mug", 5]])
    goods = ("Goods", ["Product", "Price", "Off", "Maker", "In euros"], [["Mug", 4, 10, "Ode", 3.5], ["Pot", 30, 25, "Pim", 26]])
    catalog = _people_linked([orders, goods], [("Orders", "Product", "Goods", "Product")], {})[1].catalog
    key, names = ("t0", 1), _names(catalog, "t0")
    price, off, euros = (Col("t0", names.index(f"Product{ARROW}{name}")) for name in ("Price", "Off", "In euros"))
    assert brought_figures(catalog, key) == [price, off, euros], brought_figures(catalog, key)
    called = [(key, "c01", Col("t0", 2)), (key, ROLLED_ROWS, None)]
    state, questions, asked = rolled_line_record("What did the orders come to after the discount?", catalog, called, {price: euros})
    assert list(questions) == ["brought_00"] and state["tabs"] == {"Orders": ["Order", "Product", "Units"], "Goods": ["Product", "Price", "Off", "Maker", "In euros"]}, (state, questions)
    assert questions["brought_00"]["criteria"] == {"c00": "Price", "c01": "Off", NONE: "none of them on every single row"} and asked == {"brought_00": (key, {"c00": price, "c01": off})}, (questions, asked)
    read = lambda **p: rolled_lines(asked, {"brought_00": {"c00": 0.0, "c01": 0.0, NONE: 0.0, **p}}, {price: euros})[key]     # noqa: E731
    assert read(c00=0.55, c01=0.4, none=0.05) == (price, off, euros) and read(c00=0.9, c01=0.06, none=0.04) == (price, euros) and read(c01=0.6, none=0.3) == (off,)
    assert read(c00=0.3, c01=0.2, none=0.5) == () == rolled_lines(asked, {}, {})[key], "none is likelier"
    assert rolled_line_record("How many orders are there?", catalog, ()) == ({}, {}, {}) == rolled_line_record("How many of each?", catalog, [(("g0", 0), ROLLED_ROWS, None)]), "no total needed, or one of a table no tab holds"
    made = rolled_columns(called[:1], {}, (), catalog, {key: (off,)})
    assert made == (Rolled("t0", 1, "t1", Col("t0", 2), (), (off,)),), made
    grown = rolled(catalog, made)
    assert _column(grown, f"Product{ARROW}Off")[1] == [10.0, 25.0, 10.0] and _column(grown, f"Product{ARROW}Price")[1] == [None] * 3 == _column(rolled(catalog, rolled_columns(called[:1], {}, (), catalog)), f"Product{ARROW}Off")[1]
    print("  PASS  which figure every single row needs is read key by key")


def test_which_rows_of_a_tab_count_is_read_value_by_value() -> None:
    """"Counting only the money we have actually received" leaves out what is pledged, whatever the column calls it: of each
    value of the few-valued columns the question is asked whether it is left out (closed.rolled_only). The values that
    count, or those left out where these are fewer, are the condition; a blank cell is one more; the surest column's stands
    first, and where every value is left out the one least surely so counts. No such question is asked of a key whose rows
    each name another row, nor of a tab that holds no figure of its own."""
    from engine.program.closed import Rolled, rolled_called, rolled_columns, rolled_only, rolled_only_record, rolled_record
    from engine.program.language import Col, Either, Equals, IsBlank, NotEquals, OneOf

    _plain, linked = _people_linked([SPENT, ALLOWED], [("Expenses", "Category", "Budget", "Category")], {})
    catalog = linked.catalog
    state, questions, keys = rolled_record("Which categories are over budget?", catalog)
    assert list(questions) == ["rolled_00"] and set(state["tabs"]) == {"Expenses", "Budget"} and keys["rolled_00"][0] == ("t0", 1), (state, keys)
    assert [words.split(" of ")[0] for words in questions["rolled_00"]["criteria"].values()][0] == "how many rows"
    amount = next(option for option, column in keys["rolled_00"][1].items() if column == Col("t0", 2))
    called = rolled_called(keys, {"rolled_00": {amount: 0.8, "n": 0.05, NONE: 0.1}})
    assert called == [(("t0", 1), amount, Col("t0", 2))], "one a fifth as likely as the likeliest is made too, none less so"
    assert len(rolled_called(keys, {"rolled_00": {amount: 0.5, "n": 0.3, NONE: 0.1}})) == 2 and rolled_called(keys, {"rolled_00": {amount: 0.4, NONE: 0.55}}) == [] == rolled_called(keys, {})
    _state, _questions, asked = rolled_only_record("Which categories are over budget?", catalog, called)
    status = Col("t0", 3)
    of = {value: field for field, (_key, _option, column, value) in asked.items() if column == status}
    assert set(of) == {"paid", "pending", None}

    def kept(**left):
        fields = {field: ({"y": left[str(value)], NONE: 1 - left[str(value)]} if str(value) in left else {NONE: 0.99}) for value, field in of.items()}
        return rolled_only(asked, fields).get((("t0", 1), amount))
    assert kept() is None and kept(pending=0.9) == [Either(IsBlank(status), Equals(status, "paid"))] and kept(pending=0.9, None_=0.9) == kept(pending=0.9)
    assert kept(**{"pending": 0.9, "None": 0.8}) == [Equals(status, "paid")] and kept(**{"None": 0.9}) == [OneOf(status, ("paid", "pending"))]
    assert kept(**{"paid": 0.9, "pending": 0.95}) == [IsBlank(status)] and kept(**{"paid": 0.9, "pending": 0.95, "None": 0.8}) == [IsBlank(status)]
    condition = Equals(status, "paid")
    assert rolled_columns(called, {(("t0", 1), amount): [condition]}, (), catalog) == (Rolled("t0", 1, "t1", Col("t0", 2), ()), Rolled("t0", 1, "t1", Col("t0", 2), (condition,)))
    assert NotEquals is not None
    once = (SPENT[0], SPENT[1], [SPENT[2][0], SPENT[2][2], SPENT[2][4]])
    _plain, single = _people_linked([once, ALLOWED], [("Expenses", "Category", "Budget", "Category")], {})
    assert rolled_record("Which categories are over budget?", single.catalog) == ({}, {}, {}), "each budget's one expense stands beside it already"
    bare = (ALLOWED[0], ["Category", "Owner"], [[row[0], row[2]] for row in ALLOWED[2]])
    _plain, named = _people_linked([SPENT, bare], [("Expenses", "Category", "Budget", "Category")], {})
    assert rolled_record("Which categories are over budget?", named.catalog) == ({}, {}, {})


def _parts_served(questions, rule, uploads, links, of=None, hold=lambda _database: None):
    """([the served entry's response to each question], [the form of the workbook each reads], the calls asked), all on the one
    database of a served request (``hold`` puts on it what the request's links reach), whose questions are parts of ``of``."""
    from engine import prepared
    from engine.deterministic.context import analysis_execution_context
    from tests.test_sql_ast import _hermetic_planner

    class AsServed(prepared.RequestDatabase):
        served = True
    _use_fake_reader()
    transport, database = FakeTransport(rule), AsServed(None)
    database.whole, token = of, prepared._DATABASE.set(database)
    hold(database)
    database.link_with(lambda _tables: links)
    try:
        with analysis_execution_context({"slug": "answer", "revision": 1}, "", execution_mode="verify"):     # no conversation: nothing kept is read
            planner, tables = _hermetic_planner(), normalize_tables([dict(upload) for upload in uploads])
            served = [_with_transport(transport, lambda: planner.serve([dict(upload) for upload in uploads], question)) for question in questions]     # noqa: B023
            forms = [_with_transport(transport, lambda: planner.workbook(question, tables, database)[0]) for question in questions]     # noqa: B023
    finally:
        prepared._DATABASE.reset(token)
        database.close()
    return served, forms, transport.bodies


def test_the_parts_of_a_compound_question_read_the_one_form_it_needs() -> None:
    """A compound question is answered by its parts, each read by itself on the request's one database, which holds the program
    tables of one form of its workbook (engine/prepared.py RequestDatabase.program_tables). Whether a tab's rows are to be
    added up beside another's figure is therefore asked once, of the whole question (RequestDatabase.whole, set by
    engine/knowledge.py), and every part reads that form, the part that needs no such total too. Contrast: the same parts
    asked as two questions, a database each, read a form each; and on one database without the whole question the second
    part's other form is refused, which is what the whole question is there for. An evaluator's questions share a database that
    serves no one, where a second form has tables of its own."""
    from engine import prepared
    from tests.test_answer import _counting_rule
    from tests.test_answer import _option as option_of
    from tests.test_sql_ast import _hermetic_planner

    whole = "What is the most any budget has had spent against it, and what is the highest budget there is?"
    parts = {"What is the most any budget has had spent against it?": TOTAL, "What is the highest budget there is?": "Budget"}
    rules = {part: _counting_rule({"form": "agg", "aggregate": "max", "measure": measure}) for part, measure in parts.items()}
    uploads = _uploads_of(SPENT, ALLOWED)
    links = RequestLinks({upload["name"]: tuple(upload["columns"]) for upload in uploads}, (), (), (KeyLink("Expenses", "Category", 1, "Budget", "Category", 0),), ())
    first, second = parts

    def rule(name, one, state):
        if name.startswith("rolled_"):
            return {option_of(one, "what 'Amount' of its rows"): 0.95, NONE: 0.02} if state["question"] in (whole, first) else {NONE: 0.97}
        return rules.get(state.get("question"), rules[second])(name, one, state)

    def asked(questions, of=None):
        """_parts_served, of its calls the questions the rolled one is asked"""
        served, forms, bodies = _parts_served(questions, rule, uploads, links, of)
        return served, forms, [json.loads(body["input"][len("STATE:\n"):])["question"] for body in bodies if any(name.startswith("rolled_") for name in body["questions"])]
    (most, highest), forms, of = asked(parts, whole)
    assert most["error"] is None is highest["error"] and most["result"]["rows"] == [[100]] == highest["result"]["rows"], (most["error"], highest["error"], most["result"], highest["result"])
    assert most["read_as"] == f'the highest of {TOTAL} on "Budget"' and highest["read_as"] == 'the highest of Budget on "Budget"', (most["read_as"], highest["read_as"])
    assert len(set(forms)) == 1 and of == [whole], ("one form, asked for once", forms, of)
    apart = [asked([part]) for part in parts]
    assert [served[0]["result"]["rows"] for served, _forms, _of in apart] == [[[100]], [[100]]] and [of for _served, _forms, of in apart] == [[part] for part in parts], [of for _served, _forms, of in apart]
    assert [read[0] == forms[0] for _served, read, _of in apart] == [True, False], "the second needs no total, and reads the workbook as it is"
    (_one, other), forms, _of = asked(parts)
    assert len(set(forms)) == 2 and "holds the program tables of one workbook" in str(other["error"]), (forms, other["error"])
    transport, planner, tables = FakeTransport(rule), _hermetic_planner(), normalize_tables([dict(upload) for upload in uploads])
    with prepared.scratch_database() as database:
        database.link_with(lambda _tables: links)
        chosen = [_with_transport(transport, lambda: planner.select_query(question, tables)) for question in parts]     # noqa: B023
    assert [tuple(map(tuple, one.rows[one.selected])) for one in chosen] == [((100.0,),)] * 2 and chosen[0].tables is not chosen[1].tables, "an evaluator's two questions, a form each"


def test_the_parts_of_a_compound_question_are_read_in_the_one_currency_it_wants() -> None:
    """"What did we take in US dollars, and what was the largest order?" is answered by its parts on the request's one
    database, which holds the program tables of one form of the workbook: the part that names dollars read it with its
    amounts in dollars and the other without, whose tables were then refused ("a request's database holds the program tables
    of one workbook") and the question ended in an error (found 2026-12-30 by reading the route). The currency is asked of
    the whole question, and every part reads its amounts in it. Contrasts: the parts asked as two questions read a form
    each, the second its amounts as the sheet gives them; and a whole question that names no currency wants none for either."""
    from engine.currency_intent import CURRENCY_OWN
    from tests.test_answer import _counting_rule
    from tests.test_answer import _option as option_of

    whole, plain = "What was the total amount in US dollars, and what is the highest amount of one order?", "What was the total amount, and what is the highest amount of one order?"
    dollars, own, links = f"Amount{ARROW}USD", "Amount", _links(keys=())
    first, second = parts = ("What was the total amount in US dollars?", "What is the highest amount of one order?")

    def rule(name, one, state):
        asked = state.get("question") or ""
        if name == "convert":
            return {option_of(one, "USD"): 0.97, NONE: 0.02} if "US dollars" in asked else {NONE: 0.97}
        if name == "m00":
            return {CURRENCY_OWN: 0.9}
        measure = dollars if any(dollars in str(text) for text in one["criteria"].values()) else own
        return _counting_rule({"form": "agg", "aggregate": "sum" if asked == first else "max", "answer_type": "number", "measure": measure})(name, one, state)

    served, forms, bodies = _parts_served(parts, rule, [ORDERS, CUSTOMERS], links, whole, _knowledgebase)
    assert [one["error"] for one in served] == [None, None], [one["error"] for one in served]
    assert [one["read_as"] for one in served] == [f'the total of {dollars} on "orders"', f'the highest of {dollars} on "orders"'] and len(set(forms)) == 1, ([one["read_as"] for one in served], forms)
    asked = [json.loads(body["input"][len("STATE:\n"):])["question"] for body in bodies if "convert" in body["questions"]]
    assert asked == [whole], ("the currency is asked once, of the whole question", asked)
    apart = [_parts_served([part], rule, [ORDERS, CUSTOMERS], links, None, _knowledgebase) for part in parts]
    assert [one["read_as"] for served, _forms, _bodies in apart for one in served] == [f'the total of {dollars} on "orders"', f'the highest of {own} for each Currency on "orders"'] and apart[0][1] != apart[1][1], [one["read_as"] for served, _forms, _bodies in apart for one in served]
    (_total, highest), forms, _bodies = _parts_served(parts, rule, [ORDERS, CUSTOMERS], links, None, _knowledgebase)
    assert len(set(forms)) == 2 and "holds the program tables of one workbook" in str(highest["error"]), (forms, highest["error"])
    served, forms, _bodies = _parts_served(("What was the total amount?", second), rule, [ORDERS, CUSTOMERS], links, plain, _knowledgebase)
    assert [one["error"] for one in served] == [None, None] and len(set(forms)) == 1 and all(own in one["read_as"] and dollars not in one["read_as"] for one in served), [one["read_as"] for one in served]


def test_the_key_of_a_tab_two_keys_away_over_one_column_stands_on_the_combined_sheet() -> None:
    """A line of what was spent names a category, the stock lists the categories, and that very column of the stock is a key
    into the prices': the spent lines reach the prices through a key they hold no copy of, it being their own cell again
    (Catalog.passes_on). The combined sheet shows each tab with its key, the prices' told as reached by the stock's and
    before the prices' other columns; it showed the prices without one ("What is the stock we hold worth?" over tabs that
    list the same things, 2026-12-29). A fourth tab on the same column stands after the third, reached by the third's
    key. Contrast: a tab one key away, or reached by the sheet's own key beside another, shows its key as before.
    Negative: a category the prices do not hold (Misc) has no key there."""
    from tests.test_datasets import sheet_contract
    spent = ("Spent", ["Day", "Category", "Units"], [["2026-01-05", "Travel", 3], ["2026-01-06", "Food", 1], ["2026-02-07", "Travel", 6], ["2026-02-09", "Misc", 2]])
    stock = ("Stock", ["Category", "On hand"], [["Food", 40], ["Travel", 130], ["Print", 8], ["Misc", 5]])
    prices = ("Prices", ["Category", "Price"], [["Travel", 5], ["Print", 20], ["Food", 12]])
    rates = ("Rates", ["Category", "Rate"], [["Print", 3], ["Travel", 7], ["Food", 9]])
    sheets = (spent, stock, prices, rates)
    into = lambda one, two: KeyLink(one[0], "Category", one[1].index("Category"), two[0], "Category", two[1].index("Category"))     # noqa: E731
    own, last = [["Spent", "Day", None], ["Spent", "Category", None]], [["Spent", "Units", None]]
    of_stock = [["Stock", "Category", ["Spent", "Category"]], ["Stock", "On hand", None]]
    of_prices = [["Prices", "Category", ["Stock", "Category"]], ["Prices", "Price", None]]
    of_rates = [["Rates", "Category", ["Prices", "Category"]], ["Rates", "Rate", None]]
    for tabs, keys, measure, most, shown in (
            (3, (into(spent, stock), into(stock, prices)), "Category → Category → Price", 12, of_stock + of_prices),
            (4, (into(spent, stock), into(stock, prices), into(prices, rates)), "Category → Category → Category → Rate", 9, of_stock + of_prices + of_rates),
            (2, (into(spent, stock),), "Category → On hand", 130, of_stock),
            (3, (into(spent, stock), into(spent, prices)), "Category → Price", 12, [["Prices", "Category", ["Spent", "Category"]], ["Prices", "Price", None]])):
        [response], _asked = _asked_of_two_tabs(["What is the highest figure?"], {"form": "agg", "aggregate": "max", "measure": measure}, {}, sheets=sheets[:tabs], keys=keys)
        assert response["error"] is None and response["result"]["rows"] == [[most]], (measure, response["error"], response["result"], response["read_as"])
        combined = next(view for view in response["views"] if view["op"] == "join")
        assert [[badge["table"], badge["column"], badge.get("reached_by")] for badge in combined["column_provenance"]] == own + shown + last, (measure, combined["column_provenance"])
        assert sheet_contract(response, _uploads_of(*sheets[:tabs])) == [], sheet_contract(response, _uploads_of(*sheets[:tabs]))
        if measure == "Category → Category → Price":
            keyed = [badge["table"] for badge in combined["column_provenance"]].index("Prices")
            assert [row[keyed] for row in combined["rows"]] == ["Travel", "Food", "Travel", None], combined["rows"]


LEAVES = ("Leave", ["Name", "Kind", "Days"], [["Ann Lee", "Holiday", 6], ["Ann Lee", "Sick", 8], ["Bo Day", "Holiday", 10], ["Cy Fox", "Holiday", 7], ["Cy Fox", "Holiday", 9],
                                               ["Di Orr", "Sick", 2], ["Di Orr", "Sick", 3], ["Bo Day", "Holiday", 4]])
STAFF_PAID = ("Staff", ["Name", "Department", "Salary", "Bonus"], [["Ann Lee", "Sales", 40000, 1000], ["Bo Day", "Sales", 52000, 500], ["Cy Fox", "Finance", 61000, 900],
                                                                    ["Di Orr", "Finance", 45000, 700], ["Ed Poe", "IT", 30000, 100]])


def test_a_figure_of_the_things_another_tab_names_reads_each_of_them_once() -> None:
    """"What is the total salary of everyone who took a holiday?" over a tab of leaves and one of staff was 230,000 for
    141,000, two people away twice counted twice, and its right answer stood on no list (made-up sheets, 2026-12-29). A figure
    of what another tab holds of the things a tab's lines name can read each thing once (language.READ_ONCE): an average, a total, a median, a rate, of each
    group's things, ranked and kept by, in a calculation, each worked out here by hand from the two tabs. Both programs give
    it, its sheets keep the contract and list the things once, its line says so, and no formula is claimed for it.
    Contrastive: the highest pay, a count, a figure of the line's own or one that mixes the two reads the lines as ever.
    Negative: nothing changes where no two lines name one thing, and the form refuses a figure a second line does not
    change."""
    from statistics import mean, median

    from engine.program import names as N
    from engine.program.execute import run, run_dual
    from engine.program.language import Agg, Breakdown, Calc, Check, Col, Compare, Equals, Groups, Rank, RowArithmetic, Show, Stated, read_again, read_once
    from engine.program.output import formula, read_as
    from tests.test_program import _raises, _same

    _plain, linked = _people_linked([LEAVES, STAFF_PAID], [("Leave", "Name", "Staff", "Name")], {})
    catalog, uploads = linked.catalog, _uploads_of(LEAVES, STAFF_PAID)
    at = lambda name: Col("t0", _names(catalog).index(name))     # noqa: E731
    who, kind, days, pay, bonus, department = at("Name"), at("Kind"), at("Days"), at(f"Name{ARROW}Salary"), at(f"Name{ARROW}Bonus"), at(f"Name{ARROW}Department")
    staff = {name: {"Department": of, "Salary": salary, "Bonus": more} for name, of, salary, more in STAFF_PAID[2]}
    leaves = [dict(zip(LEAVES[1], line), **staff[line[0]]) for line in LEAVES[2]]

    def once(what, keep=lambda line: True, by=None):
        """{each group's name: the figures of its people, each once}; the figures alone where nothing is grouped."""
        groups = {}
        for line in leaves:
            if keep(line):
                groups.setdefault(line[by] if by else None, {})[line["Name"]] = line[what]
        return {name: list(held.values()) for name, held in groups.items()} if by else list(groups[None].values())

    long, long_kept = (Compare(days, N.GT, 5.0),), lambda line: line["Days"] > 5
    holiday = (Equals(kind, "holiday"),)
    salaries, by_department, by_kind = once("Salary", long_kept), once("Salary", by="Department"), once("Salary", by="Kind")
    assert mean(salaries) == 51000 and mean(line["Salary"] for line in leaves if long_kept(line)) == 50800, "Ann and Cy are away twice"
    top = lambda totals, sign=1: max(totals.items(), key=lambda held: sign * held[1])     # noqa: E731
    totals = {name: sum(held) for name, held in by_department.items()}
    several = {(line["Kind"], line["Department"], line["Name"]): line["Salary"] for line in leaves}
    pairs = {}
    for (one, other, _name), held in several.items():
        pairs[(one, other)] = pairs.get((one, other), 0) + held
    group = lambda **more: Rank(N.ENTITY_GROUP, "t0", N.HIGHEST, (), pay, key=department, function=N.SUM, **more)     # noqa: E731
    cases = [
        (Agg(N.AVG, pay, "t0", long), [(mean(salaries),)]), (Agg(N.SUM, pay, "t0", holiday), [(sum(once("Salary", lambda line: line["Kind"] == "Holiday")),)]),
        (Agg(N.MEDIAN, pay, "t0", long), [(median(salaries),)]), (Agg(N.DEVIATION, pay, "t0", long), None), (Agg(N.PERCENTILE, pay, "t0", long, level=50), [(median(salaries),)]),
        (Agg(N.RATIO, RowArithmetic(bonus, N.OVER, pay), "t0", long), [(sum(once("Bonus", long_kept)) / sum(salaries),)]),
        (Agg(N.SUM, RowArithmetic(pay, N.PLUS, bonus), "t0", long), [(sum(salaries) + sum(once("Bonus", long_kept)),)]),
        (Breakdown(N.AVG, pay, "t0", (department,)), [(name, mean(held)) for name, held in by_department.items()]),
        (Breakdown(N.SUM, pay, "t0", (kind,), also=((N.AVG, pay),)), [(name, sum(held), mean(held)) for name, held in by_kind.items()]),
        (Breakdown(N.SUM, pay, "t0", (kind, department)), [(*names, held) for names, held in pairs.items()]),
        (Breakdown(N.SUM, pay, "t0", (), long, also=((N.AVG, bonus),)), [(sum(salaries), mean(once("Bonus", long_kept)))]),
        (Breakdown(N.AVG, pay, "t0", (days,), grain=f"{N.GRAIN_WIDTH}:5"), None),
        (group(), [top(totals)]), (group(every=True), sorted(totals.items(), key=lambda held: -held[1])), (group(nth=2), [sorted(totals.items(), key=lambda held: -held[1])[1]]),
        (group(ends=True), [top(totals), top(totals, -1)]), (group(each=kind), None), (group(also=kind), None), (group(by_size=True), [top(totals)]), (group(power=3, every=True), None), (group(tie=N.TIE_UP), [top(totals)]),
        (Groups("t0", department, N.SUM, (), pay, N.GT, 95000.0, listing=True), [(name,) for name, held in totals.items() if held > 95000]),
        (Groups("t0", department, N.AVG, (), pay, N.GT, 45000.0), [(sum(mean(held) > 45000 for held in by_department.values()),)]),
        (Groups("t0", department, N.SUM, (), pay, N.GT, 0.5, listing=True, share=True), [(name,) for name, held in totals.items() if held > 0.5 * sum(once("Salary"))]),
        (Groups("t0", department, N.KEPT_OVERALL, (), pay, N.GT, listing=True), [(name,) for name, held in by_department.items() if mean(held) > mean(once("Salary"))]),
        (Groups("t0", department, N.KEPT_AVERAGE, (), pay, N.GT, listing=True), [(name,) for name, held in totals.items() if held > mean(totals.values())]),
        (Calc(Agg(N.SUM, pay, "t0", long), N.OVER, Agg(N.SUM, days, "t0", long)), [(sum(salaries) / sum(line["Days"] for line in leaves if long_kept(line)),)]),
        (Stated(Agg(N.AVG, pay, "t0", long), 3, 1), [(51.0,)]), (Check(N.VERSUS, Agg(N.AVG, pay, "t0", long), N.GT, 50900.0), [("True",)]),
        (Check(N.SAME, Rank(N.ENTITY_GROUP, "t0", N.HIGHEST, (), pay, key=kind, function=N.SUM), right=Rank(N.ENTITY_GROUP, "t0", N.HIGHEST, (), bonus, key=kind, function=N.SUM)), None),
    ]
    tables = RequestTables(catalog)
    for program, wanted in cases:
        read = read_once(program, catalog)
        assert read != program and read_again(read) == program, program
        run_dual(read, tables)
        rows = [tuple(row) for row in run(read, tables).rows]
        assert wanted is None or _same(sorted(rows, key=str), sorted(wanted, key=str)), (read_as(read, catalog), rows, wanted)
        assert read_as(read, catalog) == f"{read_as(program, catalog)}, each Name counted once" and "NA()" in formula(read, tables), (read_as(read, catalog), formula(read, tables))
        response = _response(catalog, read, _served_record(catalog, read))
        assert not (broken := _census_breaks(response["views"], response, uploads)), (read_as(read, catalog), broken)
    sheets = _trail_record(catalog, read_once(Agg(N.AVG, pay, "t0", long), catalog))["views"]
    listed = next(view for view in sheets if view["label"] == "each Name, Salary once")
    assert sorted(map(tuple, listed["rows"])) == [("Ann Lee", 40000), ("Bo Day", 52000), ("Cy Fox", 61000)] and sheets[-1]["rows"] == [[51000]], (listed, sheets[-1])
    for program in (Agg(N.MAX, pay, "t0", long), Agg(N.COUNT, None, "t0", long), Agg(N.COUNT_DISTINCT, department, "t0"), Agg(N.SUM, days, "t0"), Agg(N.SUM, RowArithmetic(pay, N.TIMES, days), "t0"),
                    Breakdown(N.COUNT, None, "t0", (department,)), Breakdown(N.SUM, pay, "t0", (kind,), also=((N.SUM, days),)), Show("t0", (pay,), long, listing=True),
                    Rank(N.ENTITY_LINE, "t0", N.HIGHEST, (), pay, (who,)), Agg(N.AVG, Col("t1", 2), "t1")):
        assert read_once(program, catalog) == program, program
    assert _raises(lambda: Agg(N.MAX, pay, "t0", once=who)) and _raises(lambda: Agg(N.COUNT, None, "t0", once=who)) and _raises(lambda: Agg(N.AVG, pay, "t0", once=Col("t1", 0)))
    single = (LEAVES[0], LEAVES[1], [LEAVES[2][0], LEAVES[2][2], LEAVES[2][3], LEAVES[2][5]])
    _plain, linked = _people_linked([single, STAFF_PAID], [("Leave", "Name", "Staff", "Name")], {})
    assert read_once(Agg(N.AVG, pay, "t0"), linked.catalog) == Agg(N.AVG, pay, "t0"), "each leave names another person"
    # a fact two keys away: the credit of the customers whose orders came back, whom the returns reach through the order
    returned = ("Returns", ["Return", "Order"], [["r1", "o1"], ["r2", "o2"], ["r3", "o3"], ["r4", "o1"]])
    orders = ("Orders", ["Order", "Customer"], [["o1", "Dunn"], ["o2", "Dunn"], ["o3", "Eke"], ["o4", "Fry"]])
    credit = ("Customers", ["Customer", "Credit"], [["Dunn", 100], ["Eke", 40], ["Fry", 7]])
    _plain, linked = _people_linked([returned, orders, credit], [("Returns", "Order", "Orders", "Order"), ("Orders", "Customer", "Customers", "Customer")], {})
    catalog = linked.catalog
    reached = Agg(N.SUM, Col("t0", _names(catalog).index(f"Order{ARROW}Customer{ARROW}Credit")), "t0")
    read = read_once(reached, catalog)
    assert read.once == Col("t0", _names(catalog).index(f"Order{ARROW}Customer")), read
    tables = RequestTables(catalog)
    run_dual(read, tables)
    assert [[list(row) for row in run(program, tables).rows] for program in (reached, read)] == [[[340]], [[140]]], "Dunn's credit, once for his three returns"
    print("  PASS  a figure of the things another tab names reads each of them once")


def test_whether_a_thing_counts_once_or_for_every_line_is_a_question_of_its_own() -> None:
    """Behind each figure of what another tab holds of the things its lines name stands the same figure of each thing once,
    where that is another answer, and beside the choice one question asks which of the two is meant (closed.ONCE_QUESTION):
    "What is the average pay of the people who took leave?" is of the people, "How much did the visits bring in?" of every
    visit, though the fee stands with the class. The served answer follows it either way, and stays the choice's where it
    knows neither. Contrastive: the highest pay and a figure of the leaves' own days have no such reading, whatever is said
    of the others on their lists."""
    from tests.test_datasets import sheet_contract
    into = (KeyLink("Leave", "Name", 0, "Staff", "Name", 0),)
    question = "What is the average salary of the people who took leave?"
    reads = {"form": "agg", "aggregate": "avg", "measure": f"Name{ARROW}Salary"}
    pay = {name: salary for name, _department, salary, _bonus in STAFF_PAID[2]}
    leaves = (*LEAVES[:2], LEAVES[2][:5])     # Ann and Cy twice, Bo once
    of_people, of_leaves = sum(pay[name] for name in {line[0] for line in leaves[2]}) / 3, sum(pay[line[0]] for line in leaves[2]) / 5
    assert (of_people, of_leaves) == (51000, 50800)
    for said, wanted in (({"qa": 0.9, "qb": 0.05, NONE: 0.05}, of_people), ({"qa": 0.05, "qb": 0.9, NONE: 0.05}, of_leaves), ({"qa": 0.1, "qb": 0.1, NONE: 0.8}, of_leaves)):
        [response], asked = _asked_of_two_tabs([question], reads, {"once_1": lambda _question, said=said: said}, sheets=(leaves, STAFF_PAID), keys=into)
        assert response["error"] is None and response["result"]["rows"] == [[wanted]], (said, response["result"], response["read_as"])
        assert ("each Name counted once" in response["read_as"]) == (wanted == of_people), response["read_as"]
        assert sheet_contract(response, _uploads_of(leaves, STAFF_PAID)) == []
        [words] = [words for name, words in asked if name == "once_1"]
        assert words.startswith("Each row of 'Leave' names one Name, and several rows may name the same one. 'Staff' says of each Name its 'Salary'."), words
        assert len({words for name, words in asked if name.startswith("once_")}) == len([name for name, _words in asked if name.startswith("once_")]), "one question for each fact"
    for reads, wanted in (({"form": "agg", "aggregate": "max", "measure": f"Name{ARROW}Salary"}, 61000), ({"form": "agg", "aggregate": "avg", "measure": "Days"}, 8)):
        [response], _asked = _asked_of_two_tabs([question], reads, dict.fromkeys(("once_1", "once_2", "once_3"), lambda _question: {"qa": 0.9, "qb": 0.05, NONE: 0.05}), sheets=(leaves, STAFF_PAID), keys=into)
        assert response["error"] is None and response["result"]["rows"] == [[wanted]] and "counted once" not in response["read_as"], (response["result"], response["read_as"])
    print("  PASS  whether a thing counts once or for every line is a question of its own")


def test_what_a_sheets_notes_state_stays_with_the_connected_workbook() -> None:
    """A served question is read on the connected workbook: the statements of the titles and notes (Catalog.said) and the
    column of the lines' notes are its own as they are the plain one's, and the links' columns stand after them."""
    noted = dict(ORDERS, rows=[["Ann \\1", "Paris", "100", "EUR"], *ORDERS["rows"][1:], ["", "", "", ""], ["\\1 Paid in two parts.", "", "", ""], ["Amounts are as of June 30, 2026.", "", "", ""]])
    _key, plain, _connected_key, connected = _connected(orders=noted)
    catalog = connected.catalog
    assert [table.id for table in plain.catalog.said] == ["s0"] == [table.id for table in catalog.said] and catalog.table("s0") is plain.catalog.table("s0")
    assert "June 30, 2026" in catalog.table("s0").texts[1] and "s0" not in [table.id for table in catalog.tables]
    names = _names(catalog)
    assert names[:5] == ["Customer", "City", "Amount", "Currency", "Customer note"] and len(names) > 5, names
    assert catalog.table("t0").holds_notes(4) and not any(catalog.table("t0").holds_notes(at) for at in range(5, len(names))), "a link's column is no note"
    print("  PASS  what a sheet's notes state stays with the connected workbook")


def test_a_column_read_out_of_cells_stands_beside_them_and_is_no_lookup() -> None:
    """"What is the highest power in hp" over cells "45 kW (60 hp) @ 6000 rpm" showed a sheet "look up Power hp", its 60
    badged as the European Central Bank's, on production too, and the whole name of a sale's customer one badged as
    Wikidata's (made-up sheets, 2026-12-25): what the engine reads out of the upload's own cells is no knowledgebase's. It
    stands on a calculated sheet beside the cells it is read from, badged as read from them: a figure of a cell, a
    person's first and last name as one, reached through a key on the line of the other table, what a footnote says of
    a cell, and the one amount of a line that stands in one of two columns, 0 in the other or none. Damaged, each is
    refused: another line's figure, half a name, a note no sheet says, the lookup it was, a line's amount left out, and
    the cells it is read from left out."""
    import copy

    from engine.program import names as N
    from engine.program.language import Agg, Breakdown, Col, Compare, Equals, Show
    from tests.test_datasets import sheet_contract

    def held(uploads, prepared, program):
        record = _served_record(prepared.catalog, program)
        response = _response(prepared.catalog, program, record)
        assert not (broken := _census_breaks(response["views"], response, uploads)), broken
        read = next(view for view in response["views"] if view["op"] == "convert")
        assert (read["logical_name"], read["label"]) == ("calculated", "calculated") and "calculated" in response["deterministic"]["owed"]["stages"], read["label"]
        assert not any(view["op"] == "world_join" for view in response["views"]), [view["label"] for view in response["views"]]
        return response, response["views"].index(read)

    def refused(response, uploads, at, change, said):
        damaged = copy.deepcopy(response)
        change(damaged["views"][at])
        messages = sheet_contract(damaged, uploads)
        assert any(said in message for message in messages), (said, messages)

    def put(line, column, value):
        def change(view):
            view["rows"][line][column] = value
        return change

    cars = _upload_of("Cars", [["Car", "Power"], ["a", "45 kW (60 hp) @ 6000 rpm"], ["b", "50 kW (67 hp) @ 6100 rpm"], ["c", "61 kW (82 hp) @ 5900 rpm"], ["d", "70 kW (94 hp) @ 6400 rpm"]])
    _use_fake_reader()
    _key, prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(normalize_tables([dict(cars)])))
    hp = Col("t0", _names(prepared.catalog).index("Power hp"))
    assert not prepared.catalog.reached(hp) and prepared.catalog.read_out(hp) == ("t0", hp.position) and prepared.catalog.read_out(Col("t0", 1)) is None
    highest, _at = held([cars], prepared, Agg(N.MAX, hp, "t0"))
    response, at = held([cars], prepared, Agg(N.COUNT, None, "t0", (Compare(hp, N.GT, 70),)))
    assert highest["result"]["rows"] == [[94]] and response["result"]["rows"] == [[2]], (highest["result"], response["result"])
    assert [view["op"] for view in response["views"]] == ["convert", "filter", "group_agg"], [view["op"] for view in response["views"]]
    assert _sheet(response["views"][at])[0] == [("Cars", "Car"), ("Cars", "Power"), ("", "Power hp")], _sheet(response["views"][at])[0]
    assert response["views"][at]["column_provenance"][-1] == {"kind": "derived", "source": "Prereasoner", "column": "Power hp", "inputs": ["Power"], "operation": "read from Power"}
    refused(response, [cars], at, put(0, 2, "67"), "reads '67' where Power reads")
    refused(response, [cars], at, lambda view: view["column_provenance"][-1].update(inputs=["Weight"]), "which the sheet does not show")

    def looked_up(view):
        view.update(op="world_join", logical_name="lookup", label="look up Power hp")
        view["column_provenance"][-1] = {"kind": "reference", "source": "European Central Bank", "table": "Cars", "column": "Power hp", "operation": "knowledgebase lookup"}
    refused(response, [cars], at, looked_up, "owes a calculated sheet")

    account = _upload_of("Account", [["Day", "What", "Paid out", "Paid in"], ["2 May", "Rent", 312.5, 0], ["5 May", "Pay", "", 902.75], ["6 May", "Fuel", 41.25, "-"], ["9 May", "Refund", 0, 140.5], ["9 May", "Correction", 0, 0]])
    split = FakeTransport(lambda name, question, state: {"one": 0.97} if "in just one of its columns" in question["instructions"] else {})
    _key, prepared = _with_transport(split, lambda: prepared_workbook(normalize_tables([dict(account)])))
    amount = Col("t0", _names(prepared.catalog).index("Paid out or Paid in"))
    largest, _at = held([account], prepared, Agg(N.MAX, amount, "t0"))
    response, at = held([account], prepared, Agg(N.COUNT, None, "t0", (Compare(amount, N.GT, 100),)))
    assert largest["result"]["rows"] == [[902.75]] and response["result"]["rows"] == [[3]], (largest["result"], response["result"])
    assert response["views"][at]["column_provenance"][-1] == {"kind": "derived", "source": "Prereasoner", "column": "Paid out or Paid in", "inputs": ["Paid out", "Paid in"], "operation": "read from Paid out or Paid in"}
    heads, lines = _sheet(response["views"][at])
    assert heads[-3:] == [("Account", "Paid out"), ("Account", "Paid in"), ("", "Paid out or Paid in")] and [line[-1] for line in lines] == ["312.5", "902.75", "41.25", "140.5", "0"], (heads, lines)
    refused(response, [account], at, put(0, len(heads) - 1, "0"), "where Paid out and Paid in read")
    refused(response, [account], at, put(1, len(heads) - 1, None), "where Paid out and Paid in read")
    refused(response, [account], at, lambda view: view["column_provenance"][-1].update(inputs=["Paid out", "Balance"]), "which the sheet does not show")
    card = _upload_of("Card", [["Line", "Received", "Issued"], *([f"L{at}", *((f"{kilos} kg", "") if into else ("", f"{kilos} kg"))] for at, (kilos, into) in enumerate([(40, 1), (12, 0), (25, 1), (7, 0), (30, 0), (55, 1), (18, 1), (9, 0)], 1))])
    _key, prepared = _with_transport(split, lambda: prepared_workbook(normalize_tables([dict(card)])))
    response, at = held([card], prepared, Agg(N.COUNT, None, "t0", (Compare(Col("t0", _names(prepared.catalog).index("Received or Issued")), N.GT, 20),)))
    heads, lines = _sheet(response["views"][at])
    assert response["result"]["rows"] == [[4]] and [line[-1] for line in lines] == ["40 kg", "12 kg", "25 kg", "7 kg", "30 kg", "55 kg", "18 kg", "9 kg"], (response["result"], lines)
    refused(response, [card], at, put(1, len(heads) - 1, "13 kg"), "where Received and Issued read")

    _plain, linked = _people_linked([PEOPLE_SALES, PEOPLE_CUSTOMERS], [("Sales", "Customer", "Customers", "ID")], PEOPLE_NAMED)
    uploads = [{"name": name, "columns": header, "rows": [[str(cell) for cell in row] for row in rows]} for name, header, rows in (PEOPLE_SALES, PEOPLE_CUSTOMERS)]
    whole = Col("t0", _names(linked.catalog).index(f"Customer{ARROW}First Name and Last Name"))
    response, at = held(uploads, linked, Breakdown(N.SUM, Col("t0", 2), "t0", (whole,)))
    assert [view["op"] for view in response["views"]][:2] == ["join", "convert"] and response["deterministic"]["owed"]["combined"] == ["Customers"], response["views"]
    heads, lines = _sheet(response["views"][at])
    assert heads[-2:] == [("", "First Name and Last Name"), ("Sales", "Amount")] and lines[0][-2] == "Bo Day" and next(line for line in lines if line[0] == "s6")[-2] is None, (heads, lines)
    refused(response, uploads, at, put(0, response["views"][at]["columns"].index(next(column for column in response["views"][at]["columns"] if "_read__" in column)), "Bo"), "reads 'Bo' where First Name and Last Name reads 'bo day'")

    areas = _upload_of("Areas", [["Area", "People"], ["Elm (1)", 40], ["Oak", 25], ["Ash (2)", 30], ["Fir (1)", 10], ["Yew", 15], [None, None], ["(1) Boundary changed in 2010."], ["(2) Counted in winter."]])
    areas = {**areas, "rows": areas["rows"][:5]}     # its lines, the notes under them read from the grid
    _key, prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(normalize_tables([dict(areas)])))
    names = _names(prepared.catalog)
    note = Col("t0", names.index("Area note"))
    response, at = held([areas], prepared, Show("t0", (Col("t0", 0),), (Equals(note, "counted in winter."),)))
    assert response["views"][at]["column_provenance"][-1]["operation"] == "read from Area and the sheet's notes", response["views"][at]["column_provenance"][-1]
    refused(response, [areas], at, put(0, -1, "Boundary changed in 2011."), "'Area note' reads 'Boundary changed in 2011.'")
    print("  PASS  a column read out of cells stands beside them and is no lookup")


def test_a_key_into_its_own_tab_heads_its_lines_by_the_key() -> None:
    """"What is the job title of the person Andy Fixter reports to" (db_car_retails, 2026-12-25) read "Reports to -> Name" on
    a combined sheet as a column of the upload, which has none, and left the staff's own "Reports to" off the sheet once
    it was a key into the same tab. The boss's line of the list is a side headed by its key ("Name (Reports to)"), beside
    the person's own, the key that reaches it shown on both. Damaged, another person's name beside the key is refused, and
    a side without the key that reaches it. The contract takes the list's own columns for no side of it."""
    import copy

    from engine.program.language import Col, Equals, Show
    from tests.test_datasets import sheet_contract

    staff = ("Staff", ["Staff ID", "Name", "Reports to", "Salary"], [["E10", "Nora Bell", "", 180], ["E11", "Omar Voss", "E10", 120], ["E12", "Pia Lund", "E10", 110], ["E14", "Rosa Diaz", "E11", 80], ["E15", "Sam Cole", "E11", 70], ["E18", "Vic Stone", "E12", 60]])
    uploads = [{"name": staff[0], "columns": staff[1], "rows": [[str(cell) for cell in row] for row in staff[2]]}]
    _plain, linked = _people_linked([staff], [("Staff", "Reports to", "Staff", "Staff ID")], {"line_t0": {"c01": 0.98}})
    catalog = linked.catalog
    names = _names(catalog)
    pay = Col("t0", names.index(f"Reports to{ARROW}Salary"))
    for program, right, heads in (
            (Show("t0", (pay,), (Equals(Col("t0", 1), "rosa diaz"),)), [["120"]], ["Staff ID (Reports to)", "Name (Reports to)", "Reports to (Reports to)", "Salary (Reports to)"]),
            (Show("t0", (Col("t0", names.index(f"Reports to{ARROW}Name")),), (Equals(Col("t0", 1), "vic stone"),)), [["Pia Lund"]], ["Staff ID (Reports to)", "Name (Reports to)", "Reports to (Reports to)", "Salary (Reports to)"])):
        response = _response(catalog, program, _served_record(catalog, program))
        assert not (broken := _census_breaks(response["views"], response, uploads)), broken
        combined = response["views"][0]
        shown, lines = _sheet(combined)
        assert combined["op"] == "join" and combined["inputs"] == ["Staff"] and [head for _chip, head in shown] == [*staff[1][:3], *heads, staff[1][3]], shown
        assert [[str(cell) for cell in row] for row in response["result"]["rows"]] == right, response["result"]
        rosa = next(line for line in lines if line[1] == "Rosa Diaz")
        assert [str(cell) for cell in rosa] == ["E14", "Rosa Diaz", "E11", "E11", "Omar Voss", "E10", "120", "80"], rosa
        damaged = copy.deepcopy(response)
        at = next(at for at, badge in enumerate(damaged["views"][0]["column_provenance"]) if badge["column"] == "Name (Reports to)")
        next(line for line in damaged["views"][0]["rows"] if "Rosa Diaz" in line)[at] = "Pia Lund"
        assert any("is no line of 'Staff' through Reports to" in message for message in sheet_contract(damaged, uploads)), sheet_contract(damaged, uploads)
        damaged = copy.deepcopy(response)
        next(badge for badge in damaged["views"][0]["column_provenance"] if badge["column"] == "Staff ID (Reports to)").pop("reached_by")
        assert any("shows no key reaching 'Staff'" in message for message in sheet_contract(damaged, uploads)), sheet_contract(damaged, uploads)
    print("  PASS  a key into its own tab heads its lines by the key")


def test_the_sheet_contract_reads_a_cell_as_a_sheet_writes_it_and_each_branch_in_its_own_order() -> None:
    """Three right answers over a retailer's real files were refused by the check alone (2026-12-25): the upload writes a
    street with two spaces, a day "10/1/04" and a price "US$57,500.00", the derived sheet one space, "2004-10-01" and
    57500; and "has every customer ordered something at least once" filters the customers on one branch and combines the
    orders with their customers on the other, a "join after filter" where the two stand one after the other. A cell is held
    to the upload's as every sheet writes it, the days of a column in one order; another day, another price or other words
    are refused, and so is a join of a filtered sheet itself."""
    import copy

    from engine.program import names as N
    from engine.program.language import Absent, Agg, Col, Equals
    from tests.test_datasets import _both, sheet_contract

    upload = [["Elm Way  8", "5/31/18", "US$57,500.00", "7.5%"], ["Oak Row 2", "6/2/18", "US$1,200.00", "10%"]]
    sheet = [["Elm Way 8", "2018-05-31", "57500", "7.5%"], ["Oak Row 2", "2018-06-02", "1200", "10%"]]
    pairs = [(at, at) for at in range(4)]
    mine, theirs = _both(sheet, upload, pairs)
    assert mine == theirs, (mine, theirs)
    for line, at, cell in ((0, 0, "Elm Way 9"), (1, 1, "2018-02-06"), (1, 1, "2018-06-03"), (0, 2, "5750"), (1, 2, "57500")):
        changed = [list(row) for row in sheet]
        changed[line][at] = cell
        mine, theirs = _both(changed, upload, pairs)
        assert mine != theirs, (cell, mine)
    customers = {"name": "customers", "columns": ["Customer", "Tier", "Region"], "rows": [["Ann", "Gold", "North"], ["Bob", "Silver", "South"], ["Cy", "Gold", "South"], ["Di", "Bronze", "North"], ["Ed", "Gold", "East"]]}
    links = RequestLinks({table["name"]: tuple(table["columns"]) for table in (ORDERS, customers)}, (PLACE,), (), (KEY,), (MONEY,))
    catalog = _connected("USD", customers=customers, links=links)[3].catalog
    orders = _names(catalog)
    program = Agg(N.COUNT, None, "t1", (Equals(Col("t1", 1), "gold"),),
                  absent=Absent(Col("t1", 0), Col("t0", orders.index("Customer")), (Equals(Col("t0", orders.index(f"Customer{ARROW}Tier")), "gold"),)))
    response = _response(catalog, program, _served_record(catalog, program))
    assert not (broken := _census_breaks(response["views"], response, [ORDERS, customers])), broken
    ops = [view["op"] for view in response["views"]]
    assert "join" in ops and ops.index("filter") < ops.index("join") or ops.index("join") < ops.index("filter"), ops
    damaged = copy.deepcopy(response)
    joined, kept = (next(view for view in damaged["views"] if view["op"] == op) for op in ("join", "filter"))
    joined["inputs"] = [*joined["inputs"], kept["name"]]
    damaged["views"].sort(key=lambda view: view is not kept)
    assert any("join after filter, out of the grammar's order" in message for message in sheet_contract(damaged, [ORDERS, customers])), sheet_contract(damaged, [ORDERS, customers])
    print("  PASS  the sheet contract reads a cell as a sheet writes it and each branch in its own order")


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

    def stood_in(question, prepared, store, active_sheet=None, currency=None, spent=0):
        for way in prepared.arranged.values():
            prepared.catalog.hold(way.catalog)      # as a question that reads each layout does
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


def test_the_figures_of_a_list_the_retry_worked_out_are_rounded_as_one_alone_is() -> None:
    """What is left of each budget was told "-8.14551595875", "390.502025697" and "832.693317511", where one such figure alone
    is told to two decimals (the currency questions' run on the served entry, 2026-12-29). A column of the retry's rows that
    holds a fraction no cell of the workbook holds is one its query worked out, and the reply writes its numbers as a figure's:
    thousands parted, two decimals, or those the query rounds to. The rows themselves stay exact. Contrastive: one figure alone
    reads as it did, and so does a list of whole numbers. Negative: the sheet's own numbers stand as it writes them beside a
    figure worked out, a place's six decimals and a year."""
    from unittest.mock import patch

    from engine import retry as module
    from engine.answer_presentation import terminal_reply
    from engine.llm import WrittenQuery
    from engine.request_validation import validate_tables
    from engine.server import _parsed_tables
    from mcp_server.engine_client import shape_reason_response

    tables = _parsed_tables(validate_tables([{"name": "Depots", "data": "Depot,Team,Opened,Latitude,Km\nAsh,Red,1987,52.520008,10\n"
                                              "Birch,Red,1999,48.137154,20.5\nCedar,Red,2004,53.551086,4000\nDell,Blue,2011,50.110924,7\nElm,Blue,2015,51.227741,8"}]))

    def retried(sql):
        """The answer of the retry whose writer gives ``sql``, as served, and its reply."""
        _use_fake_reader()
        with scratch_database(), patch.object(module, "write_query", return_value=WrittenQuery(True, sql, "as asked", 0, 0)):
            response = _with_transport(FakeTransport(lambda *a: {}), lambda: TableQuery.__new__(TableQuery).retry_answer(tables, "as asked"))
        assert response["valid"] and response["check"]["state"] == "retried", response
        return response["result"]["rows"], terminal_reply(shape_reason_response(response, None))

    each = 'SELECT "Team", AVG("Km") AS "Average", COUNT(*) AS "Depots" FROM "Depots" GROUP BY "Team" ORDER BY "Team"'
    assert retried(each) == ([["Blue", 7.5, 2], ["Red", 1343.5, 3]], "- Team: Blue; Average: 7.50; Depots: 2\n- Team: Red; Average: 1,343.50; Depots: 3"), retried(each)
    rows, reply = retried('SELECT "Team", SUM("Km") / 3 AS "A third" FROM "Depots" GROUP BY "Team" ORDER BY "Team"')
    assert rows == [["Blue", 5], ["Red", 1343.5]] and reply == "- Team: Blue; A third: 5\n- Team: Red; A third: 1,343.50", (rows, reply)
    rows, reply = retried('SELECT "Depot", "Opened", "Latitude", "Km" / 7.0 AS "A day" FROM "Depots" WHERE "Team" = \'Red\' ORDER BY "Depot"')
    assert [row[3] for row in rows] == [1.42857142857, 2.92857142857, 571.428571429], rows
    assert reply == ("- Depot: Ash; Opened: 1987; Latitude: 52.520008; A day: 1.43\n- Depot: Birch; Opened: 1999; Latitude: 48.137154; A day: 2.93\n"
                     "- Depot: Cedar; Opened: 2004; Latitude: 53.551086; A day: 571.43"), reply
    rounded = 'SELECT "Team", ROUND(AVG("Km"), 3) AS "Average", ROUND(AVG("Km") * 1.0 / 7, 1) AS "A day" FROM "Depots" GROUP BY "Team" ORDER BY "Team"'
    assert retried(rounded)[1] == "- Team: Blue; Average: 7.5; A day: 1.1\n- Team: Red; Average: 1,343.5; A day: 191.9", retried(rounded)
    assert retried('SELECT AVG("Latitude") AS "Middle" FROM "Depots"')[1] == "51.11"
    assert retried('SELECT "Latitude" FROM "Depots" WHERE "Team" = \'Blue\' ORDER BY "Depot"')[1] == "- 50.110924\n- 51.227741"
    assert retried('SELECT AVG("Km") AS "Average" FROM "Depots" GROUP BY "Team" ORDER BY "Team"')[1] == "- 7.50\n- 1,343.50"
    assert retried('SELECT "Team", MAX("Opened") AS "Newest" FROM "Depots" GROUP BY "Team" ORDER BY "Team"')[1] == "- Team: Blue; Newest: 2015\n- Team: Red; Newest: 2004"
    print("  PASS  the figures of a list the retry worked out are rounded as one alone is")


def test_a_limit_over_several_columns_and_several_periods_are_told_on_their_sheet() -> None:
    """The sheet of a line's several figures held to one limit says how many of which must meet it ("where at least 2 of
    Math > 80, English > 80 and Science > 80"), and that of periods named one by one gives each its own test ("where
    (month(Sold on) = 3 or month(Sold on) = 5)"). Both conditions are of 2026-12-25, and the typed SQL counts the first
    in a sum of CASE figures, which no sheet says; "at most 2 of" them was told as "at least 0 of" (a review of the build,
    2026-12-27). The lines shown are those the condition keeps, and the dataset suite's
    contract holds of them. Contrastive: one column's own bound and one period read as they did, with no brackets and no
    "of". Negative: no label holds a word of the engine's or of SQL's count."""
    from engine.program.language import Agg, Col, Compare, CompareEach, Equals, InPeriod, InPeriods, Show, period_from_name
    from engine.program.lowering import owed
    from engine.program.names import COUNT, GT, LIMIT_MOST
    from tests.test_program import _MARKS, _SOLD_ON, _setup

    def first_sheet(catalog, program, rows):
        record = _trail_record(catalog, program)
        served = {"views": record["views"], "deterministic": {"owed": owed(program, catalog), "kept_whole": record["kept_whole"]}}
        assert not _census_breaks(record["views"], served, [{"name": "Sheet1", "columns": rows[0], "rows": rows[1:]}]), _census_breaks(record["views"], served, [{"name": "Sheet1", "columns": rows[0], "rows": rows[1:]}])
        view = record["views"][0]
        assert view["op"] == "filter" and not re.search("CASE|COUNTED|THEN|SUM", view["label"]), view["label"]
        return view["label"], [row[0] for row in view["rows"]]

    catalog, table, _tables_of = _setup(_MARKS)
    t, pupil, marks = table.id, Col(table.id, 0), tuple(Col(table.id, at) for at in (2, 3, 4))
    tests = "Math > 80, English > 80 and Science > 80"
    for (low, high), said, kept in (((3, 3), "where Math > 80 and English > 80 and Science > 80", ["Ada"]), ((1, 3), "where (Math > 80 or English > 80 or Science > 80)", ["Ada", "Bo", "Cy", "Ed", "Fay"]),
                                    ((0, 0), f"where (none of {tests})", ["Di"]), ((1, 1), f"where (exactly 1 of {tests})", ["Cy"]), ((2, 2), f"where (exactly 2 of {tests})", ["Bo", "Ed", "Fay"]),
                                    ((2, 3), f"where (at least 2 of {tests})", ["Ada", "Bo", "Ed", "Fay"]), ((0, 2), f"where (at most 2 of {tests})", ["Bo", "Cy", "Di", "Ed", "Fay"])):
        limit = CompareEach(marks, GT, 80, low, high, **({} if low else {"said": LIMIT_MOST} if high else {}))
        assert first_sheet(catalog, Agg(COUNT, None, t, (limit,)), _MARKS) == (said, kept), first_sheet(catalog, Agg(COUNT, None, t, (limit,)), _MARKS)
        assert first_sheet(catalog, Show(t, (pupil,), (limit,), listing=True), _MARKS) == (f"{said} and Pupil is not empty", kept), said
    beside = Agg(COUNT, None, t, (CompareEach(marks, GT, 80, 2, 3), Equals(Col(t, 1), "x")))
    assert first_sheet(catalog, beside, _MARKS) == (f"where (at least 2 of {tests}) and Form = 'x'", ["Ada", "Bo", "Fay"]), first_sheet(catalog, beside, _MARKS)
    assert first_sheet(catalog, Agg(COUNT, None, t, (Compare(marks[0], GT, 80),)), _MARKS) == ("where Math > 80", ["Ada", "Bo", "Ed", "Fay"])
    catalog, table, _tables_of = _setup(_SOLD_ON)
    on = lambda condition: first_sheet(catalog, Agg(COUNT, None, table.id, (condition,)), _SOLD_ON)     # noqa: E731
    any_of = lambda *names: InPeriods(Col(table.id, 1), tuple(map(period_from_name, names)))     # noqa: E731
    assert on(any_of("m03", "m05")) == ("where (month(Sold on) = 3 or month(Sold on) = 5)", ["a", "c", "e"]), on(any_of("m03", "m05"))
    assert on(any_of("2024-03", "2024-05")) == ("where ((Sold on >= 2024-03-01 and Sold on <= 2024-03-31) or (Sold on >= 2024-05-01 and Sold on <= 2024-05-31))", ["a", "c"]), on(any_of("2024-03", "2024-05"))
    assert on(InPeriod(Col(table.id, 1), period_from_name("m03"))) == ("where month(Sold on) = 3", ["a", "e"])
    assert on(InPeriod(Col(table.id, 1), period_from_name("2024-03"))) == ("where Sold on >= 2024-03-01 and Sold on <= 2024-03-31", ["a"])


def test_the_sheets_of_a_place_several_share_show_all_who_stand_there() -> None:
    """The last sheet of "the department with the second most lines" holds each department of that count, IT and Law of
    two lines each, and the dataset suite's contract recounts the places from the sheet it ranks (test_datasets._ordered,
    2026-12-25: a place was one line, and the contract asked for one). Lines, groups, pairs and kept groups alike.
    Contrastive: with an order stated for ties the sheet holds the one it puts there, and a place nobody shares its one.
    Negative: a sheet that leaves one of the two out, that shows the next place's, or that shows the top's beside them is
    refused."""
    import copy

    from engine.program.language import Col, Groups, Rank
    from engine.program.lowering import owed
    from engine.program.names import COUNT, ENTITY_GROUP, ENTITY_LINE, HIGHEST, KEPT_REPEATED, LOWEST, SUM
    from tests.test_program import _STAFF, _setup

    catalog, table, _tables_of = _setup(_STAFF)
    t, name, dept, site, pay = table.id, *(Col(table.id, at) for at in range(4))
    uploads = [{"name": "Sheet1", "columns": _STAFF[0], "rows": _STAFF[1:]}]

    def sheets(program):
        record = _trail_record(catalog, program)
        return record["views"], {"views": record["views"], "deterministic": {"owed": owed(program, catalog), "kept_whole": record["kept_whole"]}}

    counted, paid = Rank(ENTITY_GROUP, t, HIGHEST, (), key=dept, function=COUNT, nth=2), Rank(ENTITY_GROUP, t, HIGHEST, (), pay, key=dept, function=SUM, nth=2)
    change = dataclasses.replace
    for program, held in ((counted, [["IT", 2], ["Law", 2]]), (paid, [["Law", 60], ["Ops", 60]]), (change(paid, also=site, nth=4), [["Ops", "n", 30], ["Ops", "s", 30]]),
                          (change(paid, kept=Groups(t, dept, KEPT_REPEATED)), [["Law", 60], ["Ops", 60]]), (Rank(ENTITY_LINE, t, LOWEST, (), pay, (name,), nth=2), [["d", 20], ["h", 20]]),
                          (change(counted, tie="down"), [["Law", 2]]), (change(counted, nth=3), [["Art", 1]]), (change(counted, nth=1), [["Ops", 3]])):
        views, served = sheets(program)
        assert views[-1]["op"] == "topn" and views[-1]["rows"] == held, (program, views[-1]["rows"])
        assert not _census_breaks(views, served, uploads), (program, _census_breaks(views, served, uploads))
    views, served = sheets(counted)
    for rows in ([["IT", 2]], [["Art", 1]], [["Ops", 3], ["IT", 2], ["Law", 2]]):
        damaged = copy.deepcopy(served)
        damaged["views"][-1].update(rows=rows, lines=len(rows))
        assert _census_breaks(damaged["views"], damaged, uploads), f"{rows} passed for IT and Law"


def test_figures_of_two_tabs_named_alike_are_headed_by_their_tabs() -> None:
    """"Are there more members than bookings?" was right and its sheet read "number of lines", "number of lines" and
    "[number of lines] > [number of lines]": nothing said which was which (made-up tabs, 2026-12-27). Of two tables' figures
    named alike each is headed by its table's name, in the comparison and the result too. Contrastive: told apart by a
    condition, or by their own names, they stand as they did. Negative: two figures of one table are headed by no table."""
    from engine.program.language import Agg, Calc, Check, Col, Equals
    from engine.program.names import COUNT, GT, MINUS, SUM, VERSUS
    from tests.test_datasets import _sheet

    uploads = [{"name": "members", "columns": ["Name", "Amount", "Town"], "rows": [["Ann", "10", "York"], ["Bob", "20", "Hull"], ["Cy", "30", "York"], ["Di", "5", "Hull"], ["Ed", "8", "York"]]},
               {"name": "bookings", "columns": ["Room", "Amount", "Paid"], "rows": [["A", "50", "9"], ["B", "70", "8"], ["C", "10", "7"]]}]
    _use_fake_reader()
    _key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(normalize_tables(uploads)))
    count = lambda table, *where: Agg(COUNT, None, table, where)     # noqa: E731
    total = lambda table, at=1: Agg(SUM, Col(table, at), table)     # noqa: E731
    york, hull = (Equals(Col("t0", 2), town) for town in ("york", "hull"))
    lines, amounts = "number of lines", "SUM(Amount)"
    for program, first, second, sign, answer in (
            (Check(VERSUS, count("t0"), GT, right=count("t1")), f"members: {lines}", f"bookings: {lines}", ">", "Yes"), (Check(VERSUS, total("t0"), GT, right=total("t1")), f"members: {amounts}", f"bookings: {amounts}", ">", "No"),
            (Calc(total("t0"), MINUS, total("t1")), f"members: {amounts}", f"bookings: {amounts}", "-", -57),
            (Check(VERSUS, count("t0", york), GT, right=count("t1")), f"{lines} where Town = 'York'", lines, ">", "No"), (Check(VERSUS, total("t0"), GT, right=total("t1", 2)), amounts, "SUM(Paid)", ">", "Yes"),
            (Check(VERSUS, count("t0", york), GT, right=count("t0", hull)), f"{lines} where Town = 'York'", f"{lines} where Town = 'Hull'", ">", "Yes")):
        broken, views, _checked = _told_of(plain.catalog, program, uploads)
        assert not broken, (first, second, broken)
        said = f"[{first}] {sign} [{second}]"
        assert [[head for _chip, head in _sheet(view)[0]] for view in views[-3:]] == [[first, second], [first, second, said], [said]] and views[-1]["rows"] == [[answer]], (first, second, views[-1])


def test_a_yes_or_no_over_two_tables_shows_each_ones_figure_beside_the_others() -> None:
    """"Did we sell more than we spent", a figure of one tab held against another's (2026-12-26), stood on sheets nobody
    had looked at. They are each table's own figure on a sheet of its own, the two beside each other, the comparison in the
    words of both, and Yes or No: so with two totals, two averages, a line's cell of each, two counts each under its own
    condition, and the lines of April on either side.
    Contrastive: the difference of the same two figures stands on the same sheets and ends in a number, and the two ends of
    a stretch of one table, its first day and its last, are told apart by their days. Negative: another total in the second
    table's place, the first figure beside itself, a comparison its line does not give, and a No for its 1 are refused."""
    from engine.program.language import Agg, Calc, Check, Col, Equals, InPeriod, Show, period_from_name
    from engine.program.names import AVG, COUNT, EQ, GT, LT, MINUS, SUM, VERSUS
    from tests.test_datasets import _sheet

    uploads = [{"name": "sales", "columns": ["Region", "Item", "Sold", "Day"],
                "rows": [["North", "Pens", "120", "2025-03-04"], ["South", "Pens", "80", "2025-03-09"], ["North", "Caps", "45", "2025-04-02"], ["South", "Mugs", "35", "2025-04-20"]]},
               {"name": "costs", "columns": ["Office", "Kind", "Spent", "Paid on"],
                "rows": [["Hull", "Rent", "60", "2025-03-01"], ["York", "Rent", "95", "2025-03-01"], ["Hull", "Power", "20", "2025-04-15"], ["York", "Power", "25", "2025-04-16"], ["Leeds", "Rent", "70", "2025-04-01"]]}]
    _use_fake_reader()
    _key, plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepared_workbook(normalize_tables(uploads)))
    catalog = plain.catalog
    item, sold, day = (Col("t0", at) for at in (1, 2, 3))
    office, kind, spent, paid_on = (Col("t1", at) for at in range(4))
    within = lambda column, name: (InPeriod(column, period_from_name(name)),)     # noqa: E731
    days = lambda column, first, last: f"where {column} >= {first} and {column} <= {last}"     # noqa: E731
    in_all, bills, rent = Agg(SUM, sold, "t0"), Agg(SUM, spent, "t1"), (Equals(kind, "rent"),)
    april = (days("Day", "2025-04-01", "2025-04-30"), days("Paid on", "2025-04-01", "2025-04-30"))
    # worked by hand: 120 + 80 + 45 + 35 against 60 + 95 + 20 + 25 + 70, of four sales and five bills; two of pens against three rents; 45 + 35 against 20 + 25 + 70
    for title, program, first, second, sign, line, answer in (
            ("two totals", Check(VERSUS, in_all, GT, right=bills), "SUM(Sold)", "SUM(Spent)", ">", [280, 270, 1], "Yes"),
            ("two averages", Check(VERSUS, Agg(AVG, sold, "t0"), LT, right=Agg(AVG, spent, "t1")), "AVERAGE(Sold)", "AVERAGE(Spent)", "<", [70, 54, 0], "No"),
            ("a cell of each", Check(VERSUS, Show("t0", (sold,), (Equals(item, "mugs"),)), EQ, right=Show("t1", (spent,), (Equals(office, "leeds"),))), "Sold", "Spent", "=", [35, 70, 0], "No"),
            ("two counts, each under its own condition", Check(VERSUS, Agg(COUNT, None, "t0", (Equals(item, "pens"),)), LT, right=Agg(COUNT, None, "t1", rent)),
             "number of lines where Item = 'Pens'", "number of lines where Kind = 'Rent'", "<", [2, 3, 1], "Yes"),
            ("one month of both", Check(VERSUS, Agg(SUM, sold, "t0", within(day, "2025-04")), GT, right=Agg(SUM, spent, "t1", within(paid_on, "2025-04"))), "SUM(Sold)", "SUM(Spent)", ">", [80, 115, 0], "No"),
            ("the difference of the two totals", Calc(in_all, MINUS, bills), "SUM(Sold)", "SUM(Spent)", "-", [280, 270, 10], 10),
            ("the two ends of a stretch", Check(VERSUS, Agg(SUM, sold, "t0", within(day, "2025-03-04")), GT, right=Agg(SUM, sold, "t0", within(day, "2025-04-20"))),
             f"SUM(Sold) {days('Day', '2025-03-04', '2025-03-04')}", f"SUM(Sold) {days('Day', '2025-04-20', '2025-04-20')}", ">", [120, 35, 1], "Yes")):
        broken, views, checked = _told_of(catalog, program, uploads)
        assert not broken and not any(key.startswith("not made") for key in checked), (title, broken, checked)
        beside, worked, result = views[-3:]
        heads = [[head for _chip, head in _sheet(view)[0]] for view in (beside, worked, result)]
        said = f"{first} {sign} {second}" if title == "a cell of each" else f"[{first}] {sign} [{second}]"     # a figure worked out stands in brackets, a line's own cell is its column
        assert beside["label"] == f"beside {second}" and heads == [[first, second], [first, second, said], [said]], (title, beside["label"], heads)
        assert [float(cell) for cell in worked["rows"][0]] == line and [float(cell) for cell in beside["rows"][0]] == line[:2] and result["rows"] == [[answer]], (title, worked["rows"], result["rows"])
        read = [(view["label"], view["inputs"]) for view in views[:-3]]
        assert title != "two totals" or read == [("total", ["sales"]), ("total", ["costs"])], read
        assert title != "one month of both" or [held for held in read if held[0].startswith("where")] == [(april[0], ["sales"]), (april[1], ["costs"])], read

    def put(at, row):
        return lambda views: views[at]["rows"].__setitem__(0, row)
    totals = Check(VERSUS, in_all, GT, right=bills)
    for title, damage, said in (("another total for the costs", put(1, [250]), "SUM(Spent) reads 250 where 'costs' gives 270"), ("the first beside itself", put(2, [280, 280]), "t_2_crossed"),
                                ("a comparison its line does not give", put(3, [280, 270, 0]), "reads 0 where its line gives 1"), ("a No for its 1", put(4, ["No"]), "t_result")):
        broken = _told_of(catalog, totals, uploads, damage)[0]
        assert any(said in line for line in broken), (title, broken)


def test_what_a_line_comes_to_and_a_share_by_a_percent_stand_on_their_sheets_as_they_are_worked_out() -> None:
    """"Which orders come to more than 450 after the discount" (a line's amount held against a number, 2026-12-26) keeps its
    lines on a sheet headed by the amount as it is worked out, "(Units * (Price * (1 - Off))) > 450", and the units a rate
    takes off stand beside each line as "Units * Off" where the rate's cells write a percent, "(Units * Off (%)) / 100"
    where they hold whole numbers: one figure on both, which the dataset suite's contract works out again from the cells.
    Contrastive: a single line's highest amount stands beside every line's before the top one is kept. Negative: a line kept
    that comes to less, one left out that comes to more, and a share divided by 100 once more are refused."""
    from engine.program.language import Agg, Check, Col, CompareFigure, LineAmount, PercentOf, Rank, Show
    from engine.program.names import AMOUNT_LESS, ANY, COUNT, ENTITY_LINE, GT, LE, SUM
    from tests.test_datasets import _sheet

    catalog, upload = _sheet_of("orders", [["Order", "Price", "Units", "Off", "Off (%)"], ["A1", "10", "50", "10%", "10"], ["A2", "20", "40", "25%", "25"], ["A3", "8", "100", "0%", "0"],
                                           ["A4", "30", "20", "50%", "50"], ["A5", "12", "55", "5%", "5"]])
    order, price, units, off, percent = (Col("t0", at) for at in range(5))
    heads = lambda view: [head for _chip, head in _sheet(view)[0]]     # noqa: E731
    figures = lambda view, at=-1: [float(row[at]) for row in view["rows"]]     # noqa: E731
    first = lambda view: [row[0] for row in view["rows"]]     # noqa: E731

    def less(views):
        views[0]["rows"].pop()
        views[0]["lines"] -= 1
    # by hand: 10 x 50 less a tenth is 450, 20 x 40 less a quarter 600, 8 x 100 is 800, 30 x 20 less half 300, 12 x 55 less a twentieth 627
    for rate, hundredths, whole, amount, share in ((off, False, 1, "Units * (Price * (1 - Off))", "Units * Off"),
                                                   (percent, True, 100, "Units * (Price * (1 - (Off (%) / 100)))", "(Units * Off (%)) / 100")):
        net, taken = LineAmount(AMOUNT_LESS, price, units, rate, percent=hundredths), PercentOf(units, rate, whole=whole)
        numbers = "where Units is a number and Price is a number and "
        above, below, none = Show("t0", (order,), (CompareFigure(net, GT, 450.0),), listing=True), Agg(COUNT, None, "t0", (CompareFigure(net, LE, 450.0),)), Check(ANY, Agg(COUNT, None, "t0", (CompareFigure(net, GT, 800.0),)))
        for title, program, label, lines, answer in (("above", above, f"({amount}) > 450 and Order is not empty", ["A2", "A3", "A5"], [["A2"], ["A3"], ["A5"]]), ("at most", below, f"({amount}) <= 450", ["A1", "A4"], [[2]]),
                                                     ("none above", none, f"({amount}) > 800", [], [["No"]])):
            broken, views, checked = _told_of(catalog, program, [upload])
            assert not broken and checked.get("filter conditions on dropped lines") and not any(key.startswith("not made") for key in checked), (title, broken, checked)
            assert views[0]["label"] == numbers + label and first(views[0]) == lines and views[-1]["rows"] == answer, (title, views[0]["label"], first(views[0]), views[-1]["rows"])
        for change, said in ((lambda views: views[0]["rows"].__setitem__(0, ["A4", "30", "20", "0.5", "50"]), "which does not meet"), (less, "not the lines of 'orders' that meet")):
            broken = _told_of(catalog, above, [upload], change)[0]
            assert any(said in line for line in broken), (said, broken)
        broken, views, _checked = _told_of(catalog, Rank(ENTITY_LINE, "t0", measure=net, shown=(order,)), [upload])
        assert not broken and figures(views[0]) == [450, 600, 800, 300, 627] and views[-1]["rows"][0][0] == "A3", (broken, views[0]["rows"], views[-1]["rows"])
        # what the rate takes off, in units: 5, 10, none, 10 and 2.75
        broken, views, checked = _told_of(catalog, Agg(SUM, taken, "t0"), [upload])
        assert not broken and checked.get("calculated columns") and heads(views[-2])[-1] == share and figures(views[-2]) == [5, 10, 0, 10, 2.75] and figures(views[-1]) == [27.75], (broken, heads(views[-2]), views[-2]["rows"], views[-1]["rows"])
        broken = _told_of(catalog, Agg(SUM, taken, "t0"), [upload], lambda views: views[-2]["rows"][1].__setitem__(-1, "0.1"))[0]
        assert any(f"{share!r} reads" in line for line in broken), broken


def test_a_search_for_a_mark_is_told_on_its_sheet_as_it_is_sought() -> None:
    """The sheet of the lines whose handle holds "a_b" was headed "where Handle LIKE '%a_b%'", and so was any text with a
    percent or an underscore in it: the label took the text's own marks for the pattern's (review, 2026-12-25;
    deterministic/service._sought). A cell's text, a section's name and a line's label are told as they are looked for, and
    the sheet holds the lines that hold them. Contrastive: a text with no such mark reads as before. Negative: no label shows
    a pattern, its wildcards or its escape."""
    from engine.program.catalog import Catalog
    from engine.program.language import Agg, Col, Contains, InSection, OnLine, Show
    from engine.program.lowering import owed
    from engine.program.names import COUNT, ENDS, STARTS
    from engine.sheet import compile_workbook, workbook_from_json
    from tests.test_datasets import sheet_contract
    names = ["axb", "a_b", "1000 wool", "100% wool", "x_", "plain"]
    handles = [["Handle", "Amount"], *[[name, float(3 ** at)] for at, name in enumerate(names)]]
    teams = [["Item", "Amount"], ["team x5 all", ""], ["wool", 1.0], ["silk", 2.0], ["team _5 all", ""], ["cork", 4.0], ["netxpay", 16.0], ["net_pay", 32.0]]
    flat, banded = (Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows, **styles}]})))
                    for rows, styles in ((handles, {}), (teams, {"rowStyles": [[1, 1, 1, 0, 0], [4, 1, 1, 0, 0]]})))
    handle, named, item = Col(flat.tables[0].id, 0), banded.tables[0].id, Col(banded.tables[0].id, 0)
    count = lambda table, condition: Agg(COUNT, None, table, (condition,))     # noqa: E731
    for catalog, rows, program, label, lines in (
            (flat, handles, count(handle.table, Contains(handle, "a_b")), "where Handle contains 'a_b'", ["a_b"]),
            (flat, handles, count(handle.table, Contains(handle, "100% w", STARTS)), "where Handle starts with '100% w'", ["100% wool"]),
            (flat, handles, count(handle.table, Contains(handle, "_", ENDS)), "where Handle ends with '_'", ["x_"]),
            (flat, handles, count(handle.table, Contains(handle, "%", negated=True)), "where Handle does not contain '%'", ["axb", "a_b", "1000 wool", "x_", "plain"]),
            (flat, handles, count(handle.table, Contains(handle, "0 wool")), "where Handle contains '0 wool'", ["1000 wool"]),
            (banded, teams, count(named, InSection(named, "team _5 all")), "where section = 'team _5 all'", ["cork", "netxpay", "net_pay"]),
            (banded, teams, count(named, InSection(named, "m _5", partial=True)), "where section contains 'm _5'", ["cork", "netxpay", "net_pay"]),
            (banded, teams, count(named, InSection(named, "team x5 all")), "where section = 'team x5 all'", ["wool", "silk"]),
            (banded, teams, Show(named, (item,), (OnLine(named, "t_p"),)), "where line label contains 't_p'", ["net_pay"])):
        record = _trail_record(catalog, program)
        kept = next(view for view in record["views"] if (view["label"] or "").startswith("where"))
        assert kept["label"] == label, (label, [view["label"] for view in record["views"]])
        assert [row[0] for row in kept["rows"]] == lines, (label, kept["rows"])
        served = {"views": record["views"], "deterministic": {"owed": owed(program, catalog), "kept_whole": record["kept_whole"]}}
        assert not sheet_contract(served, [{"name": "Sheet1", "columns": rows[0], "rows": rows[1:]}]), (label, sheet_contract(served, [{"name": "Sheet1", "columns": rows[0], "rows": rows[1:]}]))
        assert not any(mark in (view["label"] or "") for view in record["views"] for mark in ("LIKE", "ESCAPE", "\\", "'%a", "t_p%")), [view["label"] for view in record["views"]]


def test_a_text_in_a_sheets_label_is_written_as_the_sheet_writes_it() -> None:
    """The sheet of the paths that hold a backslash was headed "where Path contains '\\\\\\\\'", one mark told as two, and the
    line of "Elm St" with a no-break space in it "where Path = 'Elm\\\\xa0St'": a label wrote a text as a program's source
    does (2026-12-26; deterministic/service._in_quotes). It stands between quotation marks as a person writes it, a text
    with an apostrophe between double ones, one that holds both with its apostrophe twice, and the contract reads each back.
    Contrastive: a text with none of these reads as before. Negative: another text in the label's place is told."""
    import copy

    from engine.program.catalog import Catalog
    from engine.program.language import Agg, Col, Contains, Equals, NotEquals
    from engine.program.lowering import owed
    from engine.program.names import COUNT, ENDS, STARTS
    from engine.program.semantics import fold
    from engine.sheet import compile_workbook, workbook_from_json
    from tests.test_datasets import sheet_contract

    paths = ["C:\\temp\\", "back\\slash", "Elm\u00a0St", "O'Brien", '5" pipe', "Bo's 5\" pipe", "plain"]
    rows = [["Path", "Amount"], *[[name, float(3 ** at)] for at, name in enumerate(paths)]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Sheet1", "rows": rows}]})))
    path, upload = Col(catalog.tables[0].id, 0), {"name": "Sheet1", "columns": rows[0], "rows": rows[1:]}
    for condition, label, lines in ((Contains(path, "\\"), "where Path contains '\\'", paths[:2]), (Contains(path, "\\", ENDS), "where Path ends with '\\'", paths[:1]),
                                    (Equals(path, fold(paths[0])), "where Path = 'C:\\temp\\'", paths[:1]), (Equals(path, fold(paths[2])), "where Path = 'Elm St'", paths[2:3]),
                                    (Equals(path, fold("O'Brien")), "where Path = \"O'Brien\"", ["O'Brien"]), (Contains(path, "o'b", STARTS), "where Path starts with \"o'b\"", ["O'Brien"]),
                                    (Equals(path, fold(paths[4])), "where Path = '5\" pipe'", paths[4:5]), (Equals(path, fold(paths[5])), "where Path = 'Bo''s 5\" pipe'", paths[5:6]),
                                    (Contains(path, "'s 5\""), "where Path contains '''s 5\"'", paths[5:6]), (NotEquals(path, "plain"), "where Path != 'plain'", paths[:6])):
        program = Agg(COUNT, None, path.table, (condition,))
        record = _trail_record(catalog, program)
        kept = next(view for view in record["views"] if (view["label"] or "").startswith("where"))
        assert kept["label"] == label, (label, [view["label"] for view in record["views"]])
        assert [" ".join(str(row[0]).split()) for row in kept["rows"]] == [" ".join(name.split()) for name in lines], (label, kept["rows"])
        served = {"views": record["views"], "deterministic": {"owed": owed(program, catalog), "kept_whole": record["kept_whole"]}}
        assert not sheet_contract(served, [upload]), (label, sheet_contract(served, [upload]))
        damaged = copy.deepcopy(served)
        next(view for view in damaged["views"] if (view["label"] or "").startswith("where"))["label"] = "where Path != \"O'Brien\"" if "!=" in label else "where Path = 'plain'"
        assert sheet_contract(damaged, [upload]), (label, "another text passed")


def test_a_tab_laid_out_anew_is_called_by_the_name_on_its_tab() -> None:
    """A question read over "Sales (US)" with each of its columns a line reads 'Year of the line with the highest Harbour on
    "Sales (US) 2 by column"', its first sheet headed "each column of table 2 of Sales (US) a line". The engine names a tab
    it lays out anew after its own identifier for the one laid out, so without a rule of its own such a sheet said
    "sales_us 2 by column" beside plain sheets that went by the names on their tabs (2026-12-25; Catalog.titled,
    Layout.titled). The read-as line, the step's label, what it reads and what the reading declares (owed) all say the tab
    as its person named it, a way at a time, and no text of the answer says the identifier.
    Contrastive: the same tab read as it lies, with no such sheet, and a tab whose own name is sales_us. Negative: a header
    and a cell that spell the identifier are the sheet's own and stay, and the choice is still asked in the engine's words."""
    from engine.program.language import Agg, Calc, Col, Equals, Rank
    from engine.program.names import COUNT, ENTITY_GROUP, ENTITY_LINE, HIGHEST, MINUS
    from tests.test_datasets import sheet_contract

    def years(word):
        return [["Kind", 2016, 2017, 2018, 2019, "", "Site", 2020, 2021, 2022, 2023], ["Public", 120, 150, 90, 210, "", "Harbour", 3, 4, 6, 5],
                ["Private", 80, 95, 130, 160, "", "Hill", 2, 2, 1, 4], [word, 10, 12, 9, 215, "", "Lake", 7, 5, 8, 9]]

    def cases(word):
        return [["Case", "Month", word, "Hours"], ["c1", "April", "Ann Lee; Bo Day", 5], ["c2", "April", "Bo Day", 3], ["c3", "May", "Cy Fox; Ann Lee", 2],
                ["c4", "May", "Cy Fox", 4], ["c5", "April", "Ann Lee; Cy Fox; Bo Day", 6], ["c6", "June", "Di Orr", 1]]

    def laid(catalog, way, index=0):
        table = next(table for table in catalog.by_id.values() if table.layout is not None and (table.layout.way, table.layout.index) == (way, index))
        return table.id, {column.name: Col(table.id, at) for at, column in enumerate(table.columns)}

    def line(way, index, by, *shown):
        def programs(catalog, word):
            table, at = laid(catalog, way, index)
            return [Rank(ENTITY_LINE, table, HIGHEST, (), at[by.format(word)], tuple(at[name] for name in shown))]
        return programs

    def most_listed(catalog, word):
        table, at = laid(catalog, "by item")
        return [Rank(ENTITY_GROUP, table, HIGHEST, (), None, key=at[word], function=COUNT)]

    def beside(catalog, word):
        """The cases that list Bo Day, of the items' sheet, less June's of the tab as it lies."""
        table, at = laid(catalog, "by item")
        own = catalog.tables[0].id
        return [Calc(Agg(COUNT, None, table, (Equals(at[word], "bo day"),)), MINUS, Agg(COUNT, None, own, (Equals(Col(own, 1), "june"),)))]

    for grid, programs, read, label, answer in (
            (years, line("by column", 0, "Public", "Year"), 'Year of the line with the highest Public on "{tab} 1 by column"', "each column of table 1 of {tab} a line", [["2019", 210]]),
            (years, line("by column", 1, "Harbour", "Year"), 'Year of the line with the highest Harbour on "{tab} 2 by column"', "each column of table 2 of {tab} a line", [["2022", 6]]),
            (years, line("by column", 0, "{}", "Year"), 'Year of the line with the highest {word} on "{tab} 1 by column"', "each column of table 1 of {tab} a line", [["2019", 215]]),
            (years, line("by change", 0, "figure: change from the year before", "Kind", "Year"), 'Kind, Year of the line with the highest figure: change from the year before on "{tab} 1 by change"',
             "each figure of table 1 of {tab} less the one before it", [["{word}", "2019", 206]]),
            (cases, beside, 'the number of lines on "{tab} by item of {word}" where {word} is "Bo Day", minus the number of lines on "{tab}" where Month is "June"', "each item of {word} in {tab} a line", [[2]]),
            (cases, most_listed, 'the {word} with the most lines on "{tab} by item of {word}"', "each item of {word} in {tab} a line", [["Ann Lee", 3], ["Bo Day", 3], ["Cy Fox", 3]])):
        for tab, word in (("Sales (US)", "Fees" if grid is years else "Officers"), ("Sales (US)", "sales_us"), ("sales_us", "Fees" if grid is years else "Officers")):
            rows, heading = grid(word), label.format(tab=tab, word=word)
            response, stated = _served_as_sent([(tab, rows)], lambda catalog: programs(catalog, word))     # noqa: B023
            assert response["valid"] and response["result"]["rows"] == [[cell.format(word=word) if isinstance(cell, str) else cell for cell in row] for row in answer], (heading, response["error"], response["result"])
            assert response["read_as"] == read.format(tab=tab, word=word) and stated == (read.format(tab="sales_us", word=word),), (response["read_as"], stated)
            sheets = [view for view in response["views"] if view["op"] == "arrange"]
            assert [(view["label"], view["inputs"]) for view in sheets] == [(heading, [tab])], (heading, [(view["label"], view["inputs"]) for view in sheets])
            assert response["deterministic"]["owed"]["arranged"] == [heading], (heading, response["deterministic"]["owed"])
            assert {name for view in response["views"] for name in view["inputs"]} <= {tab, *(view["name"] for view in response["views"])}, (heading, [(view["name"], view["inputs"]) for view in response["views"]])
            assert not (broken := sheet_contract(response, [_upload_of(tab, rows)])), (heading, broken)
            assert "sales_us" in (tab, word) or not list(_said(response, ("sales_us",))), (heading, list(_said(response, ("sales_us",))))
    # contrastive: the tab as it lies
    response, _ = _served_as_sent([("Sales (US)", cases("Officers"))], lambda catalog: [Agg(COUNT, None, catalog.tables[0].id)])
    assert response["read_as"] == 'the number of lines on "Sales (US)"' and response["deterministic"]["owed"]["arranged"] == [] and [view["inputs"] for view in response["views"]] == [["Sales (US)"]], response["views"]


def test_a_figure_read_out_of_a_cell_says_so_over_tabs_read_together() -> None:
    """The highest hp of two tabs of engines, "120 kW (160 hp)", stands in no column of either: over one tab it was shown on
    a calculated sheet beside the cell it is read from (2026-12-25), and over both together it is too, as the tabs' one
    table knows which column that is (engine/sheet/families.py, Column.of). Without it 160 was badged as the upload's own
    "Power hp", which no tab has. Contrastive: one tab's own table says the same. Negative: a figure of the tabs' own
    column, and their count of lines, owe no such sheet."""
    from engine.program import names as N
    from engine.program.language import Agg, Col, Compare, Rank

    north = [["Engine", "Power", "Weight"], ["Ant", "45 kW (60 hp)", 10], ["Bee", "60 kW (80 hp)", 30], ["Cat", "75 kW (100 hp)", 90], ["Doe", "90 kW (120 hp)", 270]]
    south = [["Engine", "Power", "Weight"], ["Elk", "30 kW (40 hp)", 20], ["Fox", "15 kW (20 hp)", 60], ["Gnu", "105 kW (140 hp)", 180], ["Hen", "120 kW (160 hp)", 540]]
    read = {"kind": "derived", "source": "Prereasoner", "column": "Power hp", "inputs": ["Power"], "operation": "read from Power"}

    def asked(kind, make):
        def programs(catalog):
            table = next(table for table in catalog.tables if (table.kind == "family") == (kind == "family"))
            return [make(table.id, {column.name: Col(table.id, at) for at, column in enumerate(table.columns)})]
        return _served_as_sent([("North", north), ("South", south)], programs)[0]

    for kind, tabs, best, count in (("family", '"North" and "South" together', ["Hen", 160], 5), ("table", '"North"', ["Doe", 120], 3)):
        for make, rows, line in ((lambda table, at: Rank(N.ENTITY_LINE, table, N.HIGHEST, (), at["Power hp"], (at["Engine"],)), [best], f"Engine of the line with the highest Power hp on {tabs}"),
                                 (lambda table, at: Agg(N.MAX, at["Power hp"], table), [[best[1]]], f"the highest of Power hp on {tabs}"),
                                 (lambda table, at: Agg(N.COUNT, None, table, (Compare(at["Power hp"], N.GT, 70),)), [[count]], f"the number of lines on {tabs} where Power hp is above 70")):
            response = asked(kind, make)
            assert response["read_as"] == line and response["result"]["rows"] == rows, (line, response["read_as"], response["result"]["rows"])
            assert response["deterministic"]["owed"]["stages"] == ["calculated"], (line, response["deterministic"]["owed"])
            read_together = [view["label"] for view in response["views"] if view["op"] == "join"]
            assert read_together == (["join North + South"] if kind == "family" else []), (line, [view["label"] for view in response["views"]])
            first = response["views"][len(read_together)]
            assert (first["op"], first["label"]) == ("convert", "calculated") and not any(view["op"] == "world_join" for view in response["views"]), (line, [view["label"] for view in response["views"]])
            assert first["column_provenance"][-1] == read, (line, first["column_provenance"])
            assert [badge.get("operation", badge["kind"]) for badge in first["column_provenance"][:-1]] == (["tab"] if kind == "family" else []) + ["input"] * 3, (line, first["column_provenance"])
            at = [badge["column"] for badge in first["column_provenance"]].index("Power")
            assert all(f"({cells[-1]} hp)" in cells[at] for cells in first["rows"]) and len(first["rows"]) == (8 if kind == "family" else 4), (line, first["rows"])
        for make in (lambda table, at: Agg(N.MAX, at["Weight"], table), lambda table, at: Agg(N.COUNT, None, table)):     # negative
            response = asked(kind, make)
            assert response["deterministic"]["owed"]["stages"] == [] and "convert" not in [view["op"] for view in response["views"]], (kind, response["views"])


TESTS = [
    test_a_yes_or_no_over_two_tables_shows_each_ones_figure_beside_the_others,
    test_figures_of_two_tabs_named_alike_are_headed_by_their_tabs,
    test_what_a_line_comes_to_and_a_share_by_a_percent_stand_on_their_sheets_as_they_are_worked_out,
    test_a_figure_read_out_of_a_cell_says_so_over_tabs_read_together,
    test_a_tab_laid_out_anew_is_called_by_the_name_on_its_tab,
    test_a_search_for_a_mark_is_told_on_its_sheet_as_it_is_sought,
    test_a_text_in_a_sheets_label_is_written_as_the_sheet_writes_it,
    test_the_sheets_of_a_place_several_share_show_all_who_stand_there,
    test_a_limit_over_several_columns_and_several_periods_are_told_on_their_sheet,
    test_a_table_is_not_counted_by_the_name_each_of_its_own_lines_has, test_keys_that_run_in_a_ring_have_one_column_that_stands_for_them_all,
         test_the_key_of_a_tab_two_keys_away_over_one_column_stands_on_the_combined_sheet, test_a_figure_of_the_things_another_tab_names_reads_each_of_them_once,
    test_whether_a_thing_counts_once_or_for_every_line_is_a_question_of_its_own, test_a_thing_given_by_its_key_is_given_with_the_name_another_tab_holds_for_it, test_a_key_into_its_own_tab_and_one_a_key_reaches_say_their_names, test_what_a_sheets_notes_state_stays_with_the_connected_workbook, test_a_trail_writes_a_time_and_a_day_without_a_year_as_the_sheet_does,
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
         test_the_sheets_of_an_answer_of_nothing_show_what_was_looked_at,
    test_the_sheet_contract_reads_numbers_and_days_as_their_column_writes_them,
    test_the_sheet_contract_reads_a_column_by_its_whole_name,
    test_the_sheet_contract_takes_one_name_typed_two_ways_for_one_group,
    test_the_sheet_contract_reads_a_list_without_the_headings_over_its_lines,
    test_the_sheet_contract_holds_a_filter_by_a_heading_to_the_lines_under_it,
    test_a_shares_two_totals_are_headed_apart_and_its_ratio_names_them,
         test_an_answer_over_sheets_alike_starts_with_the_sheet_that_combines_them,
         test_an_anchored_reading_and_an_absence_keep_the_uploads_columns_in_the_requests_words,
    test_every_program_form_reads_in_the_requests_words,
    test_every_figure_told_in_a_size_is_the_plain_one_over_it,
    test_the_sheets_of_a_figure_in_a_size_say_what_they_hold,
    test_a_sheet_laid_out_another_way_is_the_trails_first_sheet,
    test_a_sheet_of_the_changes_between_named_steps_is_held_to_its_upload,
    test_the_sheet_contract_rejects_a_rearranged_sheet_broken_each_way,
    test_a_number_with_letters_after_it_stands_in_full_on_a_rearranged_sheet,
    test_a_heading_named_by_a_figure_is_no_line_left_out,
    test_a_name_that_changed_over_the_periods_shows_the_latest_of_it,
    test_the_sheet_contract_reads_the_items_of_a_cell_however_it_writes_them,
    test_every_program_form_reads_a_rearranged_sheet,
    test_a_reading_of_the_sheet_as_it_lies_shows_no_rearranged_sheet,
    test_each_table_laid_out_anew_stands_on_a_sheet_of_its_own,
    test_a_compound_questions_part_keeps_its_rearranged_sheet,
    test_a_compound_questions_part_keeps_the_other_tabs_sheets,
    test_a_percent_reads_alike_from_the_rearranged_sheet_to_the_answer,
    test_a_workbook_kept_for_its_conversation_keeps_how_its_tables_are_laid_out,
    test_the_top_groups_figure_stands_before_it_on_the_result_alone,
    test_an_answer_over_a_table_laid_out_anew_is_served_with_its_sheet,
         test_a_served_total_is_recomputed_by_what_its_column_computes,
         test_a_count_of_groups_and_a_day_of_the_week_read_alike_on_every_sheet_once_served,
         test_a_percentile_and_a_correlation_are_headed_by_the_answers_words_once_served,
         test_a_line_picked_by_its_label_is_a_filtered_sheet_the_total_reads,
         test_the_returned_workbook_still_matches_the_execution,
         test_a_retried_answer_shows_the_rows_its_own_query_returns,
         test_the_figures_of_a_list_the_retry_worked_out_are_rounded_as_one_alone_is,
    test_a_replys_query_defines_every_step_it_reads,
    test_each_condition_a_reading_states_is_a_filtered_sheet_or_kept_whole,
         test_the_sheet_contract_rejects_a_trail_broken_each_way,
    test_a_row_label_or_position_is_a_real_filter_even_on_an_all_record_sheet,
    test_served_rank_and_output_boundaries,
    test_every_column_an_answer_leaves_lines_out_of_is_counted_whatever_its_order,
    test_an_answer_says_which_lines_its_link_matched_nothing_on,
    test_a_decided_readings_trail_names_and_badges_what_it_reads,
    test_the_retry_is_told_the_currency_a_columns_amounts_state,
    test_the_retry_reads_what_the_links_reach,
    test_a_key_matched_by_its_format_joins_through_its_mapping,
    test_a_key_and_what_it_reaches_hold_the_other_tables_values,
    test_an_answer_names_a_column_a_key_reaches_by_its_sheets_header,
    test_a_place_column_reaches_its_country_continent_currency_and_population,
    test_a_state_reaches_its_population_and_an_element_its_symbol_atomic_number_and_mass,
    test_a_currency_the_knowledgebase_holds_of_a_place_is_not_its_lines_currency,
    test_a_column_a_key_reaches_stands_in_its_own_tables_unit,
    test_a_converted_amount_stands_in_the_unit_its_amount_is_written_in,
    test_a_key_reaches_the_other_tables_columns,
    test_a_money_column_reads_in_the_target_currency_on_the_as_of_day,
    test_a_question_is_asked_alike_on_every_day,
    test_a_date_columns_rates_are_loaded_for_the_days_its_cells_are_read_as,
    test_a_sheet_that_states_its_rates_is_read_at_its_own_rates,
    test_a_currency_the_conversation_states_reads_in_the_target_currency,
    test_an_amount_is_read_in_the_target_by_what_the_sheet_says_of_it,
    test_what_an_answers_amounts_are_in_is_read_from_its_program,
    test_a_figure_worked_out_for_each_line_is_in_the_currency_of_what_it_comes_of,
    test_how_likely_a_currency_is_wanted_weighs_between_the_amounts_in_it_and_the_lines_in_it,
    test_a_sheet_laid_out_anew_is_in_the_currency_of_the_columns_it_was_laid_out_from,
    test_a_sheet_is_asked_which_currency_each_column_of_numbers_is_in, test_a_currency_only_the_number_format_shows_is_told_by_the_cells, test_what_the_marks_of_a_workbooks_amounts_stand_for_is_read_once_at_its_loading, test_amounts_written_in_several_currencies_are_read_each_at_its_own_rate,
    test_no_total_is_offered_of_a_tabs_amounts_in_several_currencies,
    test_a_sheet_says_of_each_amount_the_currency_its_own_cell_writes,
    test_a_currency_is_asked_after_where_the_question_or_the_sheet_shows_one,
    test_a_table_tells_a_currency_by_its_codes_and_signs_whatever_its_headers_say,
    test_a_requests_money_is_its_columns_of_numbers,
    test_no_figure_takes_a_money_column_and_its_conversion,
    test_the_calculation_registry_reads_a_program_by_the_requests_names,
    test_the_request_tables_hold_the_reached_columns,
    test_a_linked_value_is_read_as_one_across_the_key_and_its_column,
    test_a_place_column_few_cells_match_is_not_linked,
    test_a_place_column_of_one_value_is_linked,
    test_a_key_whose_values_repeat_adds_nothing,
    test_a_reached_column_that_restates_the_lines_own_column_is_not_added,
    test_a_figure_met_by_chance_restates_no_column,
    test_a_reached_number_the_sheet_measures_itself_is_not_added,
    test_a_column_the_loading_was_asked_of_is_as_sure_where_a_key_or_a_rate_brings_it,
    test_a_reached_number_a_key_brings_that_the_sheet_measures_itself_is_not_added,
    test_a_link_on_another_column_at_that_place_is_not_placed, test_a_link_is_placed_on_the_list_its_column_stands_in,
    test_a_link_finds_a_column_by_the_name_it_was_sent_under,
    test_a_table_with_a_place_column_takes_no_entity_link,
    test_without_links_the_workbook_is_its_own,
    test_the_preparation_is_kept_by_what_the_links_reach,
    test_a_workbook_near_the_cache_is_kept_with_its_connected_form,
    test_connecting_reads_only_the_columns_a_link_adds,
    test_select_query_reads_the_connected_workbook_and_asks_the_currency_first,
    test_the_spider_evaluator_connects_the_keys_serving_finds,
    test_a_key_of_two_columns_reaches_the_line_both_name,
    test_a_rate_by_currency_and_month_is_no_currencys_one_rate,
    test_a_column_is_one_keys,
    test_the_few_highest_numbers_a_figure_takes_are_one_filter_in_the_sheets_words,
    test_the_few_lines_another_columns_values_take_are_one_filter_in_the_sheets_words,
    test_a_column_read_out_of_cells_stands_beside_them_and_is_no_lookup,
    test_a_key_into_its_own_tab_heads_its_lines_by_the_key,
    test_the_sheet_contract_reads_a_cell_as_a_sheet_writes_it_and_each_branch_in_its_own_order,
    test_the_sheet_contract_holds_every_label_and_formula_to_the_lines_of_its_sheet,
    test_the_sheet_contract_reads_ranges_in_the_unit_their_question_states_them_in,
    test_a_lines_average_is_recomputed_from_the_sheet_that_shows_it,
    test_the_sheet_contract_orders_lines_by_the_time_of_a_day,
    test_the_sheet_contract_tells_two_moments_of_one_day_apart,
    test_the_sheet_contract_works_out_the_time_between_two_columns,
    test_a_reply_writes_percents_codes_and_places_as_a_person_does, test_amounts_written_in_millions_are_added_in_full_and_told_as_the_sheet_writes_them,
    test_an_answer_held_against_other_lines_comes_with_its_sheets,
    test_every_form_can_be_laid_out_beside_every_condition,
    test_what_a_tabs_rows_come_to_stands_beside_the_figure_another_tab_holds,
    test_a_form_with_a_tabs_total_still_shows_what_the_key_brings_and_reads_none_of_it,
    test_what_another_tabs_rows_come_to_is_no_year_and_no_peer_of_the_sheets_figures,
    test_the_contract_adds_a_tabs_rows_up_anew,
    test_several_tabs_are_gathered_into_a_line_for_each_thing_or_month_they_name,
    test_the_contract_makes_a_table_gathered_from_several_tabs_anew,
    test_the_gathered_call_offers_what_several_tabs_name,
    test_a_question_of_each_month_of_two_tabs_is_answered_off_the_table_it_needs,
    test_a_question_that_needs_a_tabs_total_is_answered_off_a_sheet_that_shows_it,
    test_what_another_tabs_rows_come_to_is_added_up_in_the_currency_a_question_wants,
    test_no_figure_of_a_tabs_rows_adds_two_currencies_up,
    test_a_figure_of_the_things_whose_rows_come_to_more_than_a_number_is_read_off_their_own_tab,
    test_a_figure_every_single_row_is_worked_out_with_stays_on_the_rows_that_are_added_up,
    test_which_figure_every_single_row_needs_is_read_key_by_key,
    test_which_rows_of_a_tab_count_is_read_value_by_value,
    test_the_parts_of_a_compound_question_read_the_one_form_it_needs, test_the_parts_of_a_compound_question_are_read_in_the_one_currency_it_wants,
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
