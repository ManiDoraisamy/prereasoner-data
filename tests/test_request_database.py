"""test_request_database.py — every question runs on its own SQLite database (engine/prepared.py).

Registered in tests/run_all.py. Hermetic: no PostgreSQL. A small base image stands in for the knowledgebase's,
and a stub for the instance's knowledge where a test reads exchange rates. Pins what the database must hold
exactly (decimal text, integers, NULLs, the knowledgebase rows a table's preparation reaches), what it must not
do again (reload an unchanged table), and how a question picks among a cell's prepared candidates.
"""
from __future__ import annotations

import sqlite3
import sys
import threading
import time
from contextlib import contextmanager, nullcontext
from decimal import Decimal
from unittest.mock import patch

import numpy as np

from engine import prepared
from engine.prepared import BaseImage, RequestDatabase, TablePreparation, table_key


def _fixture(n_rows):
    """One sheet: a text key, an integer, and a fractional decimal that must stay exact."""
    sch = [
        {"table": "sales", "name": "city", "affinity": "TEXT"},
        {"table": "sales", "name": "units", "affinity": "INTEGER"},
        {"table": "sales", "name": "revenue", "affinity": "REAL"},
    ]
    rows = [[f"city{i}", i, Decimal(f"{i}.25")] for i in range(n_rows)]
    if rows:
        rows[0][0] = None                               # a NULL must survive the load unchanged
    tablemap = {"sales": {"name": "sales", "columns": ["city", "units", "revenue"], "rows": rows}}
    return sch, tablemap


def unclaimed(conversation, key, version):
    """A claim (engine/prepared.py claim) held at once: one process, no PostgreSQL."""
    return nullcontext(prepared.Claim())


def _base(tables):
    """A BaseImage holding ``tables`` {name: (((column, PostgreSQL type), ...), rows)} and their labels table."""
    database = sqlite3.connect(":memory:")
    prepared.register_functions(database)
    catalog = {}
    for name, (columns, rows) in tables.items():
        catalog[name] = tuple(columns)
        prepared._create(database, "main", name, columns)
        prepared._insert(database, "main", name, [column for column, _type in columns], rows)
    database.execute('CREATE TABLE "_labels" ("qid" TEXT PRIMARY KEY, "label" TEXT)')
    database.execute("INSERT INTO \"_labels\" VALUES ('Q142', 'France'), ('Q30', 'United States')")
    database.commit()
    image = database.serialize()
    database.close()
    return BaseImage("test", image, catalog)


@contextmanager
def _serving(database):
    token = prepared._DATABASE.set(database)
    try:
        yield database
    finally:
        prepared._DATABASE.reset(token)
        database.close()


_CITY = (("qid", "text"), ("name", "text"), ("country", "text"), ("population", "bigint"))


def test_every_value_is_held_exactly_as_the_planner_types_it():
    """A REAL column is canonical decimal text (SQLite rounds a fraction it stores as a float), an INTEGER
    column integers, a NULL stays NULL; the decimal collation orders the text by value."""
    sch, tablemap = _fixture(12)
    database = RequestDatabase()
    try:
        connection = database.load(tablemap, sch)
        rows = connection.execute('SELECT city, units, revenue, typeof(revenue) FROM sales ORDER BY units').fetchall()
        assert rows[0] == (None, 0, "0.25", "text"), rows[0]
        assert rows[3] == ("city3", 3, "3.25", "text"), rows[3]
        ordered = [row[0] for row in connection.execute("SELECT revenue FROM sales ORDER BY revenue DESC LIMIT 3")]
        assert ordered == ["11.25", "10.25", "9.25"], ordered      # by value, not as text ('9.25' > '11.25')
        assert connection.execute("SELECT decimal_sum(revenue) FROM sales").fetchone() == ("69",)
    finally:
        database.close()


def test_large_identifier_and_scientific_decimal_use_exact_storage():
    from engine.numeric import observed_numeric_affinity
    rows = [[str(10**30), "1e-3"], [str(10**30 + 1), "2e-3"]]
    sch = [{"table": "ledger", "name": name, "affinity": observed_numeric_affinity([row[i] for row in rows])}
           for i, name in enumerate(("id", "amount"))]
    database = RequestDatabase()
    try:
        held = database.load({"ledger": {"columns": ["id", "amount"], "rows": rows}}, sch).execute(
            "SELECT id, amount FROM ledger ORDER BY id").fetchall()
        assert held == [(str(10**30), "0.001"), (str(10**30 + 1), "0.002")], held
    finally:
        database.close()


def test_an_unchanged_table_is_loaded_once_and_a_changed_one_replaced():
    """Every executor of a question loads its tables (the pool, the plan, the world checks); only the first load
    copies them, and a table whose rows changed is replaced, never appended to."""
    sch, tablemap = _fixture(3)
    database = RequestDatabase()
    created = []
    database.connection.set_trace_callback(
        lambda statement: created.append(statement) if statement.startswith("CREATE TABLE main.") else None)
    try:
        database.load(tablemap, sch)
        database.load(tablemap, sch)
        database.load({"sales": dict(tablemap["sales"], rows=list(tablemap["sales"]["rows"]))}, sch)
        assert len(created) == 1, created
        changed = {"sales": dict(tablemap["sales"], rows=tablemap["sales"]["rows"][:2])}
        assert database.load(changed, sch).execute("SELECT COUNT(*) FROM sales").fetchone() == (2,)
        assert len(created) == 2, created
        empty = {"sales": dict(tablemap["sales"], rows=[])}
        assert database.load(empty, sch).execute("SELECT COUNT(*) FROM sales").fetchone() == (0,)
    finally:
        database.close()


def test_text_folds_case_in_every_alphabet():
    """SQLite's own lower() folds only ASCII: 'ÉCOLE' never matched 'école' (PostgreSQL's did)."""
    database = RequestDatabase()
    try:
        assert database.connection.execute("SELECT lower('ÉCOLE'), upper('straße')").fetchone() == (
            "école", "STRASSE")
        assert database.connection.execute("SELECT lower(NULL)").fetchone() == (None,)
    finally:
        database.close()


def test_the_retrys_query_leaves_the_requests_deadline_armed():
    """A connection holds one progress handler. The retry's written query (engine/retry.py _run) sets its own for the
    query's time limit and, until 2026-11-28, cleared it after: every later statement of that request ran with no
    deadline at all. It arms the request's again, and while its query runs the request's deadline ends it too."""
    from engine import request_deadline
    from engine.retry import _run
    database = RequestDatabase()
    # long enough to outlive the deadline, bounded so that a missing handler fails this test instead of hanging it
    held = "json_each('[" + ",".join("0" * 400) + "]')"
    runaway = f"SELECT COUNT(*) FROM {held} AS a, {held} AS b, {held} AS c"
    token = request_deadline.begin(0.4)
    try:
        assert _run(database.connection, "SELECT 1 AS one", []) == (("one",), ((1,),))
        time.sleep(0.5)
        for statement in (lambda: database.connection.execute(runaway).fetchone(), lambda: _run(database.connection, runaway, [])):
            try:
                statement()
            except sqlite3.OperationalError as exc:
                assert "interrupt" in str(exc), exc
            else:
                raise AssertionError("a statement after the retry's query outlived the request's deadline")
    finally:
        request_deadline.end(token)
        database.close()


def test_a_statement_ends_at_the_requests_deadline():
    """The PostgreSQL statement timeout ended a runaway statement at the request's deadline; the database's
    progress handler does now."""
    from engine import request_deadline
    database = RequestDatabase()
    token = request_deadline.begin(0.05)
    try:
        time.sleep(0.1)
        try:
            database.connection.execute(
                "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT COUNT(*) FROM n").fetchone()
        except sqlite3.OperationalError as exc:
            assert "interrupt" in str(exc), exc
        else:
            raise AssertionError("a statement outlived the request's deadline")
    finally:
        request_deadline.end(token)
        database.close()


def test_a_tables_identity_ignores_the_columns_a_dataset_op_synthesizes():
    """A currency claim adds a constant code column the routes never read: the table it was added to keeps its
    preparation."""
    from engine.dataset_semantics import synthetic_currency_column
    plain = {"name": "orders", "columns": ["city", "amount"], "rows": [["Paris", 5], ["Lyon", 7]]}
    claimed = {"name": "orders", "columns": ["city", "amount", synthetic_currency_column("amount")],
               "rows": [["Paris", 5, "EUR"], ["Lyon", 7, "EUR"]]}
    assert table_key(plain) == table_key(claimed)
    assert table_key(plain) != table_key(dict(plain, rows=[["Paris", 5], ["Lyon", 8]]))


def test_a_mapping_is_one_table_per_column_listed_in_the_catalog():
    """A joined column's mapping is its own table, "<source table>_<column>-<target table>_<column>", listed in _mappings;
    writing a column's mapping again replaces that column's alone. Before (2026-11-30) every routed column of a table
    shared one "<table> connected to knowledgebase" bridge told apart by a "column" field. A column holds one mapping of
    each kind: a state column mapped into the knowledgebase and a key into another tab's state column keeps both (fresh
    dev FD-0021, 2026-12-01: the key's mapping dropped the knowledgebase's, and every served question on the 8-tab
    workbook failed on the missing table)."""
    from engine.prepared import MAPPING_KNOWLEDGEBASE, MAPPING_TABLE, MAPPINGS
    database = RequestDatabase()
    try:
        city = database.replace_mapping("orders", "city", "city", "qid", MAPPING_KNOWLEDGEBASE,
                                        [("Paris", "city", "Q90", "France", "Q515", "Q90", "")])
        country = database.replace_mapping("orders", "country", "country", "name", MAPPING_KNOWLEDGEBASE,
                                           [("FR", "country", "France", "France", "Q6256", "Q142", "")])
        product = database.replace_mapping("orders", "product", "products", "name", MAPPING_TABLE,
                                           [("acme widget", "ACME Widget"), ("Gizmo", "Gizmo")])
        again = database.replace_mapping("orders", "city", "city", "qid", MAPPING_KNOWLEDGEBASE,
                                         [("Lyon", "city", "Q456", "France", "Q515", "Q456", "")])
        assert (city, country, product) == ("orders_city-city_qid", "orders_country-country_name", "orders_product-products_name")
        assert again == city and database.mapping_of("orders", "city", MAPPING_KNOWLEDGEBASE) == city
        assert database.connection.execute(f'SELECT "value", "world_key" FROM main."{city}"').fetchall() == [("Lyon", "Q456")]
        assert database.connection.execute(f'SELECT "value", "target" FROM main."{product}" ORDER BY 1').fetchall() == [
            ("Gizmo", "Gizmo"), ("acme widget", "ACME Widget")]
        catalog = database.connection.execute(f'SELECT "name", "kind", "cells" FROM main."{MAPPINGS}" ORDER BY 1').fetchall()
        assert catalog == [(city, MAPPING_KNOWLEDGEBASE, 1), (country, MAPPING_KNOWLEDGEBASE, 1), (product, MAPPING_TABLE, 2)], catalog
        assert [row[0] for row in database.mappings("orders", MAPPING_KNOWLEDGEBASE)] == [country, city]
        assert database.mapping_of("orders", "amount", MAPPING_KNOWLEDGEBASE) is None
        # the city column is also a key into another tab's cities: its key's mapping stands beside its knowledgebase one
        keyed = database.replace_mapping("orders", "city", "stores", "city", MAPPING_TABLE, [("Lyon", "Lyon")])
        assert database.mapping_of("orders", "city", MAPPING_KNOWLEDGEBASE) == city and database.mapping_of("orders", "city", MAPPING_TABLE) == keyed
        assert database.has_table(city) and database.has_table(keyed), "neither mapping drops the other"
        again = database.replace_mapping("orders", "city", "stores", "city", MAPPING_TABLE, [("Lyon", "Lyon"), ("Paris", "Paris")])
        assert again == keyed and database.has_table(city)
    finally:
        database.close()


def _preparation(key, cities, reached_rows, labels=None):
    return TablePreparation(key, "v", {
        "columns": {"city": {"type": "city", "cells": cities}},
        "reached": {"city": {"columns": [column for column, _type in _CITY], "rows": reached_rows}},
        "labels": labels or {},
        "cities": [],
    })


def test_a_preparations_entities_are_held_once_with_every_row():
    """Two tables naming one city hold its rows once; an entity with two rows keeps both, as the knowledgebase
    join read them."""
    first = _preparation("a" * 64, {}, [["Q90", "Paris", "Q142", 1], ["Q90", "Paris", "Q142", 2]], {"Q90": "Paris"})
    second = _preparation("b" * 64, {}, [["Q90", "Paris", "Q142", 1], ["Q456", "Lyon", "Q142", 5]])
    database = RequestDatabase(_base({"city": (_CITY, [])}))
    try:
        database.add_preparation(first)
        database.add_preparation(second)
        database.add_preparation(first)
        held = database.connection.execute(
            'SELECT qid, population FROM knowledgebase."city" ORDER BY qid, population').fetchall()
        assert held == [("Q456", 5), ("Q90", 1), ("Q90", 2)], held
        assert database.labels(["Q90", "Q142", "Q999"]) == {"Q90": "Paris", "Q142": "France"}
    finally:
        database.close()


def test_a_questions_country_never_chooses_a_cells_city():
    """A cell's city is the name's primary city, then the most populous; a typo's is its nearest. The country a
    question names filters rows and never chooses among a cell's namesakes: choosing Paris, Texas under 'in the
    United States' let every namesake pass the filter ("total amount in the United States in euros" counted the
    London and Paris orders, tests.test_question_families, 2026-10-27)."""
    from engine.knowledge_query import KnowledgeQuery

    table = {"name": "orders", "columns": ["city"], "rows": [["Paris"], ["Pariss"]]}
    cities = {"Paris": [["Q90", "France", True, 2100000, 1.0], ["Q830149", "United States", False, 25000, 1.0]],
              "Pariss": [["Q90", "France", True, 2100000, 0.93], ["Q830149", "United States", False, 25000, 0.91]]}
    reached = [["Q90", "Paris", "Q142", 2100000], ["Q830149", "Paris", "Q30", 25000]]
    query = object.__new__(KnowledgeQuery)
    with _serving(RequestDatabase(_base({"city": (_CITY, [])}))) as database:
        database.add_preparation(_preparation("c" * 64, cities, reached), table)
        assert query._city_pairs([table], "orders", "city") == [("Paris", "Q90"), ("Pariss", "Q90")]


def test_a_conversion_holds_one_rate_row_per_currency_and_day():
    """A second conversion in the same question (another target currency) fills its column on the rows the first
    held: a second row for a currency and day would double every converted total."""
    columns = (("currency_code", "text"), ("date", "date"), ("rate_to_usd", "numeric"), ("rate_to_gbp", "numeric"),
               ("updated_at", "text"), ("source", "text"), ("source_release_id", "text"))
    table = {("2026-10-01",): [("EUR", "2026-10-01", Decimal("1.1"), Decimal("0.86"), "u", "ecb", "r1")],
             ("2026-10-02",): [("EUR", "2026-10-02", Decimal("1.2"), Decimal("0.87"), "u", "ecb", "r1")]}

    def rates(_knowledge, wanted, days):
        names = ("currency_code", "date") + tuple(sorted(wanted))
        index = {name: i for i, (name, _type) in enumerate(columns)}
        rows = [tuple(row[index[name]] for name in names) for day in days for row in table[(day,)]]
        return names, rows

    database = RequestDatabase(_base({"exchange_rate": (columns, [])}))
    try:
        with patch.object(prepared.Knowledge, "exchange_rates", rates):
            database.load_rates(["rate_to_usd"], ["2026-10-01"])
            database.load_rates(["rate_to_gbp"], ["2026-10-01", "2026-10-02"])
        held = database.connection.execute(
            'SELECT currency_code, date, rate_to_usd, rate_to_gbp FROM knowledgebase."exchange_rate" '
            'ORDER BY date').fetchall()
        assert held == [("EUR", "2026-10-01", "1.1", "0.86"), ("EUR", "2026-10-02", "1.2", "0.87")], held
    finally:
        database.close()


def test_a_preparation_round_trips_through_its_stored_form():
    record = {"routes": [["orders", "city", "city"]], "typing": [{"table": "orders", "column": "city"}],
              "columns": {"city": {"type": "city", "cells": {"Paris": [["Q90", "France", True, 1, 1.0]]}}},
              "nongeo": {}, "reached": {}, "labels": {"Q90": "Paris"}}
    stored = TablePreparation("d" * 64, "v", record)
    loaded = TablePreparation.decode("d" * 64, "v", stored.encode())
    assert loaded.routes == {("orders", "city"): "city"} and loaded.labels == {"Q90": "Paris"}
    assert loaded.columns == record["columns"] and loaded.typing == record["typing"]


def test_a_decimal_result_compares_with_an_untyped_number():
    """A SUM, an AVG and a calculation read as decimal text on the request database, and SQLite orders any text
    above any number: "cities with total sales over 100" kept every city when its HAVING compared decimal_sum(...)
    with the readers' untyped Literal(100) (2026-10-27). Each comparison of a decimal value with a number is exact,
    whichever side says what."""
    from engine.sql_ast import (Aggregate, ColumnRef, Comparison, InPredicate, Literal, ScalarSubquery, SelectItem,
                                SelectQuery, SQLType, render_query)
    from engine.tables import TableQuery

    sch = [{"table": "s", "name": "city", "affinity": "TEXT"},
           {"table": "s", "name": "sales", "affinity": "INTEGER"},
           {"table": "s", "name": "revenue", "affinity": "REAL"}]
    tablemap = {"s": {"name": "s", "columns": ["city", "sales", "revenue"],
                      "rows": [["Tokyo", 100, Decimal("99.5")], ["Osaka", 200, Decimal("100.25")],
                               ["Nagoya", 50, Decimal("7")], ["Lyon", 30, Decimal("0.5")]]}}
    city = ColumnRef("s", "city", SQLType.TEXT)
    sales = ColumnRef("s", "sales", SQLType.INTEGER)
    revenue = ColumnRef("s", "revenue", SQLType.REAL)

    def cities(**clauses):
        query = SelectQuery((SelectItem(city),), "s", **clauses)
        _columns, rows = TableQuery().execute(tablemap, sch, render_query(query), query=query)
        return sorted(row[0] for row in rows)

    assert cities(group_by=(city,), having=Comparison(Aggregate("SUM", sales), ">", Literal(100))) == ["Osaka"]
    assert cities(group_by=(city,), having=Comparison(Aggregate("SUM", revenue), ">", Literal(100))) == ["Osaka"]
    assert cities(group_by=(city,), having=Comparison(Aggregate("MAX", sales), "<", Literal(Decimal("50.5")))) == [
        "Lyon", "Nagoya"]
    average = ScalarSubquery(SelectQuery((SelectItem(Aggregate("AVG", sales)),), "s"))
    assert cities(where=Comparison(sales, ">", average)) == ["Osaka", "Tokyo"]
    assert cities(group_by=(city,), having=InPredicate(Aggregate("SUM", revenue), (Literal(7), Literal(100.25)))) == [
        "Nagoya", "Osaka"]
    assert cities(group_by=(city,), having=InPredicate(Aggregate("SUM", revenue), (Literal(7), Literal(100.25)),
                                                       negated=True)) == ["Lyon", "Tokyo"]
    # An integer compares with a number as itself: no decimal function where nothing reads as text.
    assert "decimal_cmp" not in render_query(SelectQuery((SelectItem(city),), "s",
                                                         where=Comparison(sales, ">", Literal(100))),
                                             dialect="sqlite_decimal")


def test_a_synced_sheets_vectors_are_kept_once_and_read_by_a_question_on_any_instance():
    """A 10,000-line sheet's first question spent 124 s encoding its 2,024 targets with the stock model (demo gate,
    2026-11-20; about 4 minutes at 4 vCPU, past the request's deadline). The sync's background preparation encodes them
    once and keeps them for the conversation (keep_sheet_vectors); a question on another process holds them before its
    reading (hold_sheet_vectors) and encodes none of them."""
    import engine.llm as llm
    import engine.program.stock as stock
    from engine.deterministic.context import analysis_execution_context
    from engine.tables import normalize_tables
    from tests.test_answer import FakeBackbone, FakeTransport

    class Counting(FakeBackbone):
        def __init__(self):
            self.read = []

        def encode_texts(self, texts, **kw):
            self.read.extend(texts)
            return super().encode_texts(texts, **kw)

    stored = {}
    def read(conversation, keys, version):
        return {key: stored[(conversation, key, version)] for key in keys if (conversation, key, version) in stored}
    def store(conversation, key, version, blob):
        stored[(conversation, key, version)] = blob
    tables = normalize_tables([{"name": "orders", "columns": ["Order", "Status", "Amount"],
                                "rows": [[f"o{i}", ["Shipped", "Returned", "Delivered"][i % 3], i] for i in range(30)]}])
    held_reader, held_transport = stock._READER, llm.DECISIONS_TRANSPORT
    try:
        llm.DECISIONS_TRANSPORT = FakeTransport(lambda name, question, state: {})
        with patch.object(prepared, "read_stored_records", read), patch.object(prepared, "store_record", store), \
                patch.object(prepared, "read_records_at", lambda conversation, version: {
                    key: blob for (held, key, at), blob in stored.items() if held == conversation and at == version}), \
                patch.object(prepared, "claim", unclaimed):
            stock._READER = stock.StockReader(background := Counting())
            assert prepared.keep_sheet_vectors(tables, "conv-1") == 1
            assert {"returned", "o7", "Status"} <= set(background.read), "the cells and the column names"
            assert prepared.keep_sheet_vectors(tables, "conv-1") == 0, "a kept table is not encoded again"
            assert prepared.keep_sheet_vectors(tables, None) == 0, "no conversation keeps nothing"
            texts, vectors = prepared.vector_entries(next(iter(stored.values())))
            assert vectors.dtype == np.float16 and vectors.shape == (len(texts), FakeBackbone.dim)
            assert np.array_equal(vectors, stock._READER.encode(texts).astype(np.float16)), "the reader's own vectors"

            stock._READER = stock.StockReader(question := Counting())     # another instance
            _key, workbook = prepared.prepared_workbook(tables)
            served = RequestDatabase(_base({}))
            try:
                with analysis_execution_context(None, "conv-1"):
                    prepared.hold_sheet_vectors(tables, served)
                stock._READER.read("how many orders were returned?", workbook.catalog, workbook.decoder, workbook.targets)
            finally:
                served.close()
            assert not set(question.read) & set(texts), "the question encodes none of the kept targets, only its phrases"

            stock._READER = stock.StockReader(scratch := Counting())
            with analysis_execution_context(None, "conv-1"):
                prepared.hold_sheet_vectors(tables, RequestDatabase())
            stock._READER.read("how many orders were returned?", workbook.catalog, workbook.decoder, workbook.targets)
            assert "returned" in scratch.read, "a scratch database reads nothing stored"

            # A workbook of several tabs is kept as the one workbook a question reads (test_scale's six tabs encoded
            # each tab under its own token bound, six times what the question reads, in 132 s), compiled once.
            customers = normalize_tables([{"name": "customers", "columns": ["Customer", "Tier"],
                                           "rows": [[f"c{i}", ["Gold", "Silver"][i % 2]] for i in range(12)]}])
            both = tables + customers
            compiled = []
            held_prepare = prepared.prepared_workbook
            stored.clear()
            with patch.object(prepared, "prepared_workbook",
                              lambda chosen, conversation=None: compiled.append(len(chosen)) or held_prepare(chosen, conversation)):
                stock._READER = stock.StockReader(background := Counting())
                assert prepared.keep_sheet_vectors(both, "conv-2") == 1 and compiled == [2] and len(stored) == 1, (compiled, len(stored))
            assert {"returned", "gold", "Tier"} <= set(background.read), sorted(set(background.read))[:40]
            stock._READER = stock.StockReader(question := Counting())     # another instance, the same two tables
            _key, workbook = prepared.prepared_workbook(both)
            served = RequestDatabase(_base({}))
            try:
                with analysis_execution_context(None, "conv-2"):
                    prepared.hold_sheet_vectors(both, served)
                stock._READER.read("which gold customers returned orders?", workbook.catalog, workbook.decoder, workbook.targets)
            finally:
                served.close()
            kept, _vectors = prepared.vector_entries(next(iter(stored.values())))
            assert not set(question.read) & set(kept), "the question reads the kept workbook's vectors"
    finally:
        stock._READER, llm.DECISIONS_TRANSPORT = held_reader, held_transport


def test_a_changed_upload_encodes_only_the_texts_new_to_it():
    """A conversation's sheet re-synced with rows added (a router resends a chat's CSV on every turn, an edited sheet
    syncs again) is another workbook, and its vectors were encoded whole again: most of a large sheet's re-sync. The
    vectors the conversation keeps for its earlier upload are held first, so only the texts new to this one are
    encoded, on any instance."""
    import engine.llm as llm
    import engine.program.stock as stock
    from engine.tables import normalize_tables
    from tests.test_answer import FakeBackbone, FakeTransport

    class Counting(FakeBackbone):
        def __init__(self):
            self.read = []

        def encode_texts(self, texts, **kw):
            self.read.extend(texts)
            return super().encode_texts(texts, **kw)

    stored = {}
    def read(conversation, keys, version):
        return {key: stored[(conversation, key, version)] for key in keys if (conversation, key, version) in stored}
    def store(conversation, key, version, blob):
        stored[(conversation, key, version)] = blob
    def read_at(conversation, version):
        return {key: blob for (held, key, at), blob in stored.items() if held == conversation and at == version}
    statuses = ["Shipped", "Returned", "Delivered"]
    first = normalize_tables([{"name": "orders", "columns": ["Order", "Status", "Amount"],
                               "rows": [[f"o{i}", statuses[i % 3], i] for i in range(30)]}])
    grown = normalize_tables([{"name": "orders", "columns": ["Order", "Status", "Amount"],
                               "rows": [[f"o{i}", (statuses + ["Lost"])[i % 4] if i >= 30 else statuses[i % 3], i] for i in range(34)]}])
    held_reader, held_transport = stock._READER, llm.DECISIONS_TRANSPORT
    try:
        llm.DECISIONS_TRANSPORT = FakeTransport(lambda name, question, state: {})
        with patch.object(prepared, "read_stored_records", read), patch.object(prepared, "store_record", store), \
                patch.object(prepared, "read_records_at", read_at), patch.object(prepared, "claim", unclaimed):
            stock._READER = stock.StockReader(Counting())
            assert prepared.keep_sheet_vectors(first, "conv-1") == 1
            stock._READER = stock.StockReader(again := Counting())        # the re-sync, on another instance
            assert prepared.keep_sheet_vectors(grown, "conv-1") == 1
            assert {"o30", "o33"} <= set(again.read), "the new rows' texts are encoded"
            assert not {"o7", "returned", "Status"} & set(again.read), sorted(again.read)
            stock._READER = stock.StockReader(other := Counting())        # another conversation holds nothing of it
            assert prepared.keep_sheet_vectors(grown, "conv-2") == 1 and "o7" in other.read
    finally:
        stock._READER, llm.DECISIONS_TRANSPORT = held_reader, held_transport


def test_a_question_keeps_the_vectors_no_record_keeps_at_this_version():
    """A sheet's vectors are kept when it syncs, and a conversation opened again does not sync. When the record's format
    changed (VECTORS_FORMAT 1 -> 2), every existing conversation's first question on each new instance encoded its whole
    workbook again and kept nothing: 1,443 texts, 60 s of an 87 s answer at the release gate of 29b597f5. A question that
    finds no record at this version keeps the vectors beside it, in the background and once at a time in a process, so
    a question on any later instance holds them and encodes none."""
    import threading

    import engine.llm as llm
    import engine.program.stock as stock
    from engine.deterministic.context import analysis_execution_context
    from engine.tables import normalize_tables
    from tests.test_answer import FakeBackbone, FakeTransport

    class Counting(FakeBackbone):
        def __init__(self):
            self.read = []

        def encode_texts(self, texts, **kw):
            self.read.extend(texts)
            return super().encode_texts(texts, **kw)

    stored = {}
    def read(conversation, keys, version):
        return {key: stored[(conversation, key, version)] for key in keys if (conversation, key, version) in stored}
    def store(conversation, key, version, blob):
        stored[(conversation, key, version)] = blob
    tables = normalize_tables([{"name": "orders", "columns": ["Order", "Status", "Amount"],
                                "rows": [[f"o{i}", ["Shipped", "Returned", "Delivered"][i % 3], i] for i in range(30)]}])
    key, version = prepared.vectors_key(tables), prepared.vectors_version()
    stored[("conv-3", key, "vectors|1|older")] = b"a record of another format"
    prepared._HELD_VECTORS.clear()                  # an earlier test's process held these same sheets
    held_reader, held_transport = stock._READER, llm.DECISIONS_TRANSPORT
    try:
        llm.DECISIONS_TRANSPORT = FakeTransport(lambda name, question, state: {})
        with patch.object(prepared, "read_stored_records", read), patch.object(prepared, "store_record", store), \
                patch.object(prepared, "read_records_at", lambda conversation, version: {}), \
                patch.object(prepared, "claim", unclaimed):
            stock._READER = stock.StockReader(Counting())
            served = RequestDatabase(_base({}))
            try:
                with analysis_execution_context(None, "conv-3"):
                    keeping = prepared.hold_sheet_vectors(tables, served)
                assert keeping is not None, "no record at this version: the question keeps the vectors"
                keeping.join(30)
                assert ("conv-3", key, version) in stored, sorted(stored)
                with analysis_execution_context(None, "conv-3"):
                    assert prepared.hold_sheet_vectors(tables, served) is None, "a kept record is held, not kept again"

                # One keeping at a time in a process: a second question meanwhile starts none.
                stored.pop(("conv-3", key, version))
                prepared._HELD_VECTORS.clear()
                release = threading.Event()
                held_keep = prepared.keep_sheet_vectors
                with patch.object(prepared, "keep_sheet_vectors", lambda *a: release.wait(30) and held_keep(*a)):
                    with analysis_execution_context(None, "conv-3"):
                        first = prepared.hold_sheet_vectors(tables, served)
                        second = prepared.hold_sheet_vectors(tables, served)
                    release.set()
                    first.join(30)
                assert first is not None and second is None, (first, second)
                assert ("conv-3", key, version) in stored
            finally:
                served.close()
            with analysis_execution_context(None, "conv-3"):
                assert prepared.hold_sheet_vectors(tables, RequestDatabase()) is None, "a scratch database keeps nothing"

            prepared._HELD_VECTORS.clear()
            stock._READER = stock.StockReader(later := Counting())        # a later instance
            _key, workbook = prepared.prepared_workbook(tables)
            served = RequestDatabase(_base({}))
            try:
                with analysis_execution_context(None, "conv-3"):
                    assert prepared.hold_sheet_vectors(tables, served) is None
                stock._READER.read("how many orders were returned?", workbook.catalog, workbook.decoder, workbook.targets)
            finally:
                served.close()
            kept, _vectors = prepared.vector_entries(stored[("conv-3", key, version)])
            assert not set(later.read) & set(kept), "a later instance encodes none of the kept texts"
    finally:
        stock._READER, llm.DECISIONS_TRANSPORT = held_reader, held_transport


class _AdvisoryLocks:
    """PostgreSQL's session advisory locks as the claim uses them (engine/prepared.py claim): each connection a
    session, a lock held until it is unlocked or its connection closes, a blocking lock that waits at most the
    connection's lock_timeout. ``connect`` stands in for engine.pg._pg."""

    def __init__(self):
        self.owners = {}
        self.changed = threading.Condition()
        self.waits = 0

    def connect(self):
        locks = self

        class Cursor:
            result = None

            def __init__(self, connection):
                self.connection = connection

            def execute(self, statement, params=None):
                if "set_config('lock_timeout'" in statement:
                    self.connection.timeout = int(params[0]) / 1000
                    self.result = (params[0], params[1])
                    return
                key = params
                with locks.changed:
                    if "pg_try_advisory_lock" in statement:
                        free = locks.owners.get(key) in (None, self.connection)
                        if free:
                            locks.owners[key] = self.connection
                        self.result = (free,)
                    elif "pg_advisory_lock" in statement:
                        locks.waits += 1
                        if not locks.changed.wait_for(lambda: locks.owners.get(key) in (None, self.connection),
                                                      timeout=self.connection.timeout):
                            import psycopg2.errors
                            raise psycopg2.errors.LockNotAvailable("canceling statement due to lock timeout")
                        locks.owners[key] = self.connection
                        self.result = ("",)
                    else:
                        raise AssertionError(statement)

            def fetchone(self):
                return self.result

        class Connection:
            timeout = None

            def cursor(self):
                return Cursor(self)

            def commit(self):
                pass

            def rollback(self):
                pass

            def close(self):
                with locks.changed:
                    for key in [key for key, owner in locks.owners.items() if owner is self]:
                        del locks.owners[key]
                    locks.changed.notify_all()

        return Connection()


def test_a_record_another_instance_is_computing_is_waited_for_not_computed_again():
    """The 12,165-row childcare file was prepared twice at once: its sync's preparation on one instance (70.5 s) and its
    first question's on another (83.5 s), each computing the same records (release gate of 29b597f5, 2026-12-12). The
    instance computing a record claims it (engine/prepared.py claim: a PostgreSQL session advisory lock); one that finds
    it claimed waits for it and reads the record stored, and prepares it itself only when the other ended without one.
    A question likewise waits for the vectors another instance keeps (the sync's), while its own instance
    prepares the tables."""
    import threading

    locks, stored = _AdvisoryLocks(), {}

    def read(conversation, keys, version):
        return {key: stored[(conversation, key, version)] for key in keys if (conversation, key, version) in stored}

    def store(conversation, key, version, blob):
        stored[(conversation, key, version)] = blob

    began, release, computed = threading.Event(), threading.Event(), []

    class Slow:                                         # the instance that took the sync
        def prepare_table(self, table):
            computed.append("sync")
            began.set()
            assert release.wait(30)
            return {"routes": [[table["name"], "city", "city"]]}

    class Question:                                     # the instance that took the question
        def prepare_table(self, table):
            computed.append("question")
            return {"routes": [[table["name"], "city", "city"]]}

    class Failing:
        def prepare_table(self, table):
            computed.append("failed")
            began.set()
            assert release.wait(30)
            raise RuntimeError("the instance stopped")

    table = {"name": "sites", "columns": ["city"], "rows": [["Paris"], ["Lyon"]]}
    with patch("engine.pg._pg", locks.connect), patch.object(prepared, "read_stored_records", read), \
            patch.object(prepared, "store_record", store), \
            patch.object(prepared.Knowledge, "versions", lambda self: ("world", "entity")):
        # claim: held at once by the first; a second waits until the first's block ends; none without a conversation
        with prepared.claim("conv-1", "k", "v") as held:
            assert held.waited is False and prepared.claimed_here("conv-1", "k", "v")
        assert not prepared.claimed_here("conv-1", "k", "v") and not locks.owners, "released when the block ends"
        with prepared.claim(None, "k", "v") as held:
            assert held.waited is False and not locks.owners, "nothing is claimed without a conversation"

        got = {}
        sync = threading.Thread(target=lambda: got.setdefault("sync", prepared.Preparations().get(Slow(), table, "conv-1")))
        sync.start()
        assert began.wait(30)
        asking = threading.Thread(target=lambda: got.setdefault("question", prepared.Preparations().get(Question(), table, "conv-1")))
        asking.start()
        while locks.waits == 0:
            time.sleep(0.01)                            # the question waits on the sync's claim
        release.set()
        sync.join(30)
        asking.join(30)
        assert computed == ["sync"], f"the question waited for the sync's preparation and computed none: {computed}"
        assert got["question"].routes == got["sync"].routes == {("sites", "city"): "city"}
        assert not locks.owners

        # the claimant ended without a record: the waiting instance prepares it itself
        stored.clear(); computed.clear(); began.clear(); release.clear(); got.clear()
        failing = threading.Thread(target=lambda: _swallow(lambda: prepared.Preparations().get(Failing(), table, "conv-2")))
        failing.start()
        assert began.wait(30)
        asking = threading.Thread(target=lambda: got.setdefault("question", prepared.Preparations().get(Question(), table, "conv-2")))
        asking.start()
        while locks.waits < 2:
            time.sleep(0.01)
        release.set()
        failing.join(30)
        asking.join(30)
        assert computed == ["failed", "question"] and got["question"].routes == {("sites", "city"): "city"}, computed

        # a wait ends with the request's budget: the record is read again, then computed unclaimed
        with prepared.claim("conv-3", "k", "v"):
            holder = dict(locks.owners)
            with patch("engine.request_deadline.remaining", lambda: 0.05):
                with prepared.claim("conv-3", "k", "v") as held:
                    assert held.waited is True and locks.owners == holder, "the wait ended; the first still holds it"
        assert not locks.owners
    print("  PASS  a record another instance is computing is waited for, not computed again")


def test_a_prepared_workbook_is_read_by_another_instance_not_prepared_again():
    """The browser's sync and the chat's question reach the engine by different routes, and the 12,165-row childcare
    file's first question compiled and prepared its workbook on its own instance (12.8 s and 3.7 s) while the sync's
    instance held it (release gate of 29b597f5, 2026-12-12). A served request's prepared workbook is kept in
    chat.prepared_table, its claim held until it is stored, and read back by another instance; a workbook under the floor
    or outside a conversation is neither read nor stored, and a record naming what the reader refuses (a function, a
    class of another module) is prepared again."""
    import pickle
    import zlib
    from pathlib import PurePosixPath

    import engine.program.answer as answer
    from engine.deterministic.context import analysis_execution_context
    from engine.tables import normalize_tables

    tables = normalize_tables([{"name": "sites", "columns": ["County", "Sites"], "rows": [["Albany", "30"], ["Bronx", "50"]]}])
    small = normalize_tables([{"name": "sites", "columns": ["County"], "rows": [["Erie"]]}])
    locks, stored, calls, claimed_while_storing = _AdvisoryLocks(), {}, [], []

    def read(conversation, keys, version):
        return {key: stored[(conversation, key, version)] for key in keys if (conversation, key, version) in stored}

    def store(conversation, key, version, blob):
        claimed_while_storing.append(bool(locks.owners))
        stored[(conversation, key, version)] = blob

    def prepare(workbook):
        calls.append(len(workbook.tabs))
        return answer.Prepared(None, None, {"t0": ([], [])}, {"3/1/2024": "2024-03-01"}, frozenset({("t0.1", "t0.2")}),
                               {"t0": 3})

    def stored_once(count):
        until = time.monotonic() + 10
        while (len(claimed_while_storing) < count or locks.owners) and time.monotonic() < until:
            time.sleep(0.01)                            # the store runs after the block, the claim held until it ends

    with patch("engine.pg._pg", locks.connect), patch.object(prepared, "read_stored_records", read), \
            patch.object(prepared, "store_record", store), patch.object(answer, "prepare", prepare), \
            patch.object(prepared, "WORKBOOK_STORED_CELLS", 4), patch.dict(prepared._WORKBOOKS, clear=True):
        with analysis_execution_context(None, "conv-1"):
            key, first = prepared.prepared_workbook(tables)               # the instance that took the sync
        stored_once(1)
        assert calls == [1] and len(stored) == 1 and claimed_while_storing == [True] and not locks.owners, \
            (calls, len(stored), claimed_while_storing, locks.owners)
        prepared._WORKBOOKS.clear()                                       # the instance that took the question
        with analysis_execution_context(None, "conv-1"):
            again_key, again = prepared.prepared_workbook(tables)
        assert calls == [1], f"read from the store, not prepared again: {calls}"
        assert again_key == key and again == first and again is not first

        prepared.prepared_workbook(small, "conv-1")                       # under the floor: neither read nor stored
        prepared._WORKBOOKS.clear()
        prepared.prepared_workbook(tables)                                # outside a conversation: prepared, not read
        stored_once(1)
        assert calls == [1, 1, 1] and len(stored) == 1, (calls, len(stored))

        for refused in (print, answer.answer, PurePosixPath("cells")):
            blob = zlib.compress(pickle.dumps(refused, protocol=5), 1)
            try:
                prepared.workbook_from_blob(blob)
            except pickle.UnpicklingError:
                pass
            else:
                raise AssertionError(f"a stored workbook naming {refused!r} was read")
        (slot,) = stored
        stored[slot] = zlib.compress(pickle.dumps(print, protocol=5), 1)
        prepared._WORKBOOKS.clear()
        with analysis_execution_context(None, "conv-1"):
            prepared.prepared_workbook(tables)
        stored_once(2)
        assert calls == [1, 1, 1, 1] and prepared.workbook_from_blob(stored[slot]) == first, \
            "a record the reader refuses is prepared again and stored as it should be"
    print("  PASS  a prepared workbook is read by another instance, not prepared again")


def _swallow(call):
    try:
        call()
    except RuntimeError:
        pass


def test_a_question_waits_for_the_vectors_another_instance_keeps():
    """The sync keeps a workbook's vectors (prepare_sheets), and a question that arrives meanwhile on another
    instance found no record and encoded them itself, beside its own instance's preparation of the tables: the 2 MB
    childcare file's 1,327 texts, 105 s at an instance's speed (2026-12-11). It waits for the record the other instance
    is keeping (its claim) and holds it; kept by its own process, the question encodes them beside it."""
    import threading

    import engine.llm as llm
    import engine.program.stock as stock
    from engine.deterministic.context import analysis_execution_context
    from engine.tables import normalize_tables
    from tests.test_answer import FakeBackbone, FakeTransport

    class Counting(FakeBackbone):
        def __init__(self):
            self.read = []

        def encode_texts(self, texts, **kw):
            self.read.extend(texts)
            return super().encode_texts(texts, **kw)

    locks, stored = _AdvisoryLocks(), {}

    def read(conversation, keys, version):
        return {key: stored[(conversation, key, version)] for key in keys if (conversation, key, version) in stored}

    def store(conversation, key, version, blob):
        stored[(conversation, key, version)] = blob

    tables = normalize_tables([{"name": "orders", "columns": ["Order", "Status", "Amount"],
                                "rows": [[f"o{i}", ["Shipped", "Returned", "Delivered"][i % 3], i] for i in range(30)]}])
    key, version = prepared.vectors_key(tables), prepared.vectors_version()
    prepared._HELD_VECTORS.clear()
    held_reader, held_transport = stock._READER, llm.DECISIONS_TRANSPORT
    try:
        llm.DECISIONS_TRANSPORT = FakeTransport(lambda name, question, state: {})
        with patch("engine.pg._pg", locks.connect), patch.object(prepared, "read_stored_records", read), \
                patch.object(prepared, "store_record", store), \
                patch.object(prepared, "read_records_at", lambda conversation, version: {}):
            stock._READER = stock.StockReader(Counting())               # the sync's instance encodes them
            texts, vectors = stock._READER.vectors(stock.workbook_texts(*_targets(tables)))
            claimed, release = threading.Event(), threading.Event()

            def sync():                                 # another process's claim: its own session's lock
                connection = locks.connect()
                connection.cursor().execute("SELECT pg_try_advisory_lock(%s, hashtext(%s))",
                                            (prepared.CLAIM_CLASS, f"conv-1|{key}|{version}"))
                claimed.set()
                assert release.wait(30)
                store("conv-1", key, version, prepared.vector_record(texts, vectors))
                connection.close()

            keeping = threading.Thread(target=sync)
            keeping.start()
            assert claimed.wait(30)
            stock._READER = stock.StockReader(question := Counting())   # the question's instance
            _key, workbook = prepared.prepared_workbook(tables)
            served = RequestDatabase(_base({}))
            try:
                threading.Timer(0.2, release.set).start()
                with analysis_execution_context(None, "conv-1"):
                    assert prepared.hold_sheet_vectors(tables, served) is None, "it waited and held the record"
                stock._READER.read("how many orders were returned?", workbook.catalog, workbook.decoder, workbook.targets)
            finally:
                served.close()
            keeping.join(30)
            assert locks.waits == 1
            assert not set(question.read) & set(texts), "the question encodes none of the texts the sync kept"
    finally:
        stock._READER, llm.DECISIONS_TRANSPORT = held_reader, held_transport
    print("  PASS  a question waits for the vectors another instance keeps")


def _targets(tables):
    _key, workbook = prepared.prepared_workbook(tables)
    return workbook.catalog, workbook.targets


def test_a_preparations_version_moves_only_with_what_a_preparation_reads():
    """A table's preparation reads the stock model, the typed column head and the word vectors. Its version hashed the
    whole bundle manifest, so promoting the mark formula (967137f0) made every stored preparation another version's,
    and every existing conversation prepared its tables again on its first question after the release (the 2 MB
    file's 70 s). A promoted mark formula or key head keeps the version; the head, the words or the model move it."""
    import json
    import tempfile
    from pathlib import Path

    import engine.config as config

    def identity(manifest):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "weights_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            with patch.object(config, "DATA_DIR", folder):
                return prepared._model_identity()

    manifest = {"base_models": {"bge-m3": {"files": {"model.safetensors": "aa"}}},
                "committed_artifacts": {"kb_table_head.json": {"sha256": "h1"}, "key_head.json": {"sha256": "k1"},
                                        "mark.json": {"sha256": "m1"}},
                "files": {"kb_table_head.npz": "n1", "kb_words/vectors.npy": "w1", "encoder.pt": "e1"},
                "revision": "r1"}
    base = identity(manifest)

    def moved(part, name, value):
        changed = json.loads(json.dumps(manifest))
        changed[part][name] = value
        return identity(changed) != base

    assert not moved("committed_artifacts", "mark.json", {"sha256": "m2"}), "a promoted mark formula keeps preparations"
    assert not moved("committed_artifacts", "key_head.json", {"sha256": "k2"}), "a promoted key head keeps them"
    assert not moved("files", "encoder.pt", "e2"), "and so does a weight no preparation reads"
    assert identity({**manifest, "revision": "r2"}) == base, "and the bundle's revision"
    assert moved("committed_artifacts", "kb_table_head.json", {"sha256": "h2"}), "the typed head moves them"
    assert moved("files", "kb_table_head.npz", "n2") and moved("files", "kb_words/vectors.npy", "w2"), "so do its weights and the words"
    assert moved("base_models", "bge-m3", {"files": {"model.safetensors": "bb"}}), "and the stock model"


def test_a_workbook_is_prepared_once_while_requests_wait_for_it():
    """A synced 30,000-line sheet's background preparation compiles its workbook (prepare_sheets), and a question that
    arrived meanwhile compiled it again beside it on the same CPUs. One preparation of a workbook runs at a time: a
    request that finds it in progress waits and reads its result. A different workbook prepares at once, and a
    preparation that fails leaves the waiting request to prepare it itself."""
    import threading
    import engine.program.answer as answer
    from engine.tables import normalize_tables

    tables = normalize_tables([{"name": "orders", "columns": ["Order", "Amount"], "rows": [["a", "1"], ["b", "2"]]}])
    other = normalize_tables([{"name": "orders", "columns": ["Order", "Amount"], "rows": [["c", "3"]]}])
    calls, started, release = [], threading.Event(), threading.Event()

    def slow(workbook):
        calls.append(workbook)
        started.set()
        release.wait(5)
        return object()

    with patch.object(answer, "prepare", slow), patch.dict(prepared._WORKBOOKS, clear=True):
        results = []
        first = threading.Thread(target=lambda: results.append(prepared.prepared_workbook(tables)))
        first.start()
        assert started.wait(5)
        second = threading.Thread(target=lambda: results.append(prepared.prepared_workbook(tables)))
        second.start()
        time.sleep(0.2)
        assert len(calls) == 1, "the second request waits for the preparation in progress"
        prepared.prepared_workbook(other)     # contrastive: another workbook does not wait
        release.set()
        first.join(5); second.join(5)
        assert len(calls) == 2 and results[0] == results[1], (len(calls), results)

    failures = []

    def failing(workbook):
        failures.append(workbook)
        if len(failures) == 1:
            started.set()
            release.wait(5)
            raise RuntimeError("the date-typing call failed")
        return "prepared by the waiter"

    started.clear(); release.clear()
    with patch.object(answer, "prepare", failing), patch.dict(prepared._WORKBOOKS, clear=True):
        errors, results = [], []

        def first_request():
            try:
                prepared.prepared_workbook(tables)
            except RuntimeError as error:
                errors.append(error)

        first = threading.Thread(target=first_request)
        first.start()
        assert started.wait(5)
        second = threading.Thread(target=lambda: results.append(prepared.prepared_workbook(tables)))
        second.start()
        time.sleep(0.2)
        release.set()
        first.join(5); second.join(5)
        assert errors and results and results[0][1] == "prepared by the waiter" and len(failures) == 2, (errors, results)
    assert not prepared._PREPARING


def test_a_workbook_past_the_cache_is_prepared_once_for_every_request_waiting_on_it_and_once_a_request():
    """Section 25, K4 (2026-12-20): one preparation of a workbook runs at a time, and a request that found it in progress
    waited, then looked for it among the kept ones: a workbook past the cache (WORKBOOK_CACHE_CELLS) was not kept, so
    each waiter prepared it again, one after another (two copies of one large file asked at once prepared it twice).
    The waiters now read the preparation they waited on, kept or not, and a request that reads its workbook again (a
    retry, a second pass) is given the one it read. Contrastive: a workbook within the cache is kept and read as before,
    and another request prepares a workbook past the cache again."""
    import threading
    import engine.program.answer as answer
    from engine.tables import normalize_tables

    tables = normalize_tables([{"name": "orders", "columns": ["Order", "Amount"], "rows": [["a", "1"], ["b", "2"]]}])
    calls, started, release = [], threading.Event(), threading.Event()

    def slow(workbook):
        calls.append(workbook)
        started.set()
        release.wait(5)
        return object()

    with patch.object(answer, "prepare", slow), patch.dict(prepared._WORKBOOKS, clear=True), \
            patch.object(prepared, "WORKBOOK_CACHE_CELLS", 1):
        results = []
        first = threading.Thread(target=lambda: results.append(prepared.prepared_workbook(tables)))
        first.start()
        assert started.wait(5)
        waiting = [threading.Thread(target=lambda: results.append(prepared.prepared_workbook(tables))) for _ in range(3)]
        for thread in waiting:
            thread.start()
        time.sleep(0.2)
        release.set()
        first.join(5)
        for thread in waiting:
            thread.join(5)
        assert len(calls) == 1 and len(results) == 4 and len({id(result[1]) for result in results}) == 1, (len(calls), results)
        assert not prepared._WORKBOOKS, "a workbook past the cache is not kept"
        prepared.prepared_workbook(tables)
        assert len(calls) == 2, "another request prepares it again"

        database = prepared.RequestDatabase()
        token = prepared._DATABASE.set(database)
        try:
            once = prepared.prepared_workbook(tables)
            again = prepared.prepared_workbook(tables)
        finally:
            prepared._DATABASE.reset(token)
            database.close()
        assert len(calls) == 3 and once[1] is again[1], "a request reads its workbook once"

    with patch.object(answer, "prepare", slow), patch.dict(prepared._WORKBOOKS, clear=True):
        calls.clear()
        kept = prepared.prepared_workbook(tables)
        assert prepared.prepared_workbook(tables)[1] is kept[1] and len(calls) == 1, "within the cache it is kept"
    assert not prepared._PREPARING


def test_two_workbooks_at_the_cell_limit_are_kept():
    """The cache's cells were a number of their own (2,000,000) beside the upload's cell limit. With the limit alone
    raised to 2,500,000, DataBench test's 079_Coffee (2,236,740 cells) passed the cache: two requests on it prepared it
    twice (105 s and 103 s on the workstation, 2026-12-22), where a workbook within the cache is prepared once. The
    cache holds twice the cells an upload may hold, whatever the limit, so a workbook at the limit is kept beside a
    second of its size. On a tree that raises the limit alone the first assertion fails. Contrastive: a third workbook
    of that size lets the least recently used go, and a workbook past the cache is not kept."""
    import engine.request_validation as limits

    most = limits.MAX_UPLOAD_CELLS
    assert prepared.WORKBOOK_CACHE_CELLS == 2 * most, (prepared.WORKBOOK_CACHE_CELLS, most)
    with patch.dict(prepared._WORKBOOKS, clear=True):
        prepared._keep_workbook("workbook", "its preparation", most)
        prepared._keep_workbook("second", "its preparation", most)
        assert list(prepared._WORKBOOKS) == ["workbook", "second"], list(prepared._WORKBOOKS)
        prepared._keep_workbook("another", "its preparation", most)
        assert list(prepared._WORKBOOKS) == ["second", "another"], "the least recently used is let go"
        prepared._keep_workbook("past the cache", "its preparation", 2 * most + 1)
        assert list(prepared._WORKBOOKS) == ["second", "another"], "a workbook past the cache is not kept"


def test_a_workbook_is_kept_with_its_connected_forms_and_let_go_with_them():
    """A connected form (connected_workbook) holds more cells than its workbook, so a workbook near the cache's cells
    passed them with its form, and the cache let go of its least recently used entry: the workbook's own preparation.
    DataBench test's 079_Coffee with a column of US states (2,385,872 cells, its form 2,982,320, a cache of 5,000,000)
    kept its form alone, and each of four questions read or prepared the workbook again and connected it again (170 s,
    193 s, 154 s and 169 s through the served entry on the workstation, 2026-12-22). The workbook a request is reading
    is kept with the two forms a request reads, past the cache; workbooks go whole, the least recently read first, a
    workbook as recently read as its latest read part. Contrastive: a third form lets the least recently read form go;
    within the cache nothing goes; a form whose workbook is not kept, or that is past the cache alone, is not kept."""
    keep, kept = prepared._keep_workbook, prepared._WORKBOOKS
    with patch.object(prepared, "WORKBOOK_CACHE_CELLS", 10), patch.dict(kept, clear=True):
        keep("book", "its preparation", 6)
        keep("book+links", "connected", 8, of="book")
        assert list(kept) == ["book", "book+links"], f"the workbook a request reads is let go for its connected form: {list(kept)}"
        keep("book+dollars", "connected, in dollars", 8, of="book")
        assert list(kept) == ["book", "book+links", "book+dollars"], f"the two forms one request reads are kept: {list(kept)}"
        keep("book+euros", "connected, in euros", 8, of="book")
        assert list(kept) == ["book", "book+dollars", "book+euros"], f"past them the least recently read form goes, never the workbook: {list(kept)}"
        keep("other", "its preparation", 3)
        assert list(kept) == ["other"], f"a workbook let go goes with its forms: {list(kept)}"
        keep("gone+links", "connected", 2, of="gone")
        assert list(kept) == ["other"], f"a form is kept only with its workbook: {list(kept)}"
        keep("small", "its preparation", 2)
        keep("small+links", "connected", 3, of="small")
        assert list(kept) == ["other", "small", "small+links"], f"within the cache nothing goes: {list(kept)}"
        keep("third", "its preparation", 4)
        assert list(kept) == ["small", "small+links", "third"], f"the least recently read workbook goes: {list(kept)}"
        with prepared._WORKBOOKS_LOCK:
            kept.move_to_end("small+links")              # a question reads small's connected form (connected_workbook)
        keep("fourth", "its preparation", 3)
        assert list(kept) == ["small", "small+links", "fourth"], f"a workbook is as recently read as its latest read part: {list(kept)}"
        prepared._make_room(6)                            # before a large workbook is prepared
        assert list(kept) == ["fourth"], f"room is made of whole workbooks: {list(kept)}"
        keep("fourth+links", "connected", 11, of="fourth")
        assert list(kept) == ["fourth"], f"a form past the cache alone is not kept: {list(kept)}"


def test_large_workbooks_are_prepared_and_written_one_at_a_time_and_a_small_one_waits_for_nothing():
    """Two workbooks of DataBench test's 079_Coffee's size (2,236,740 cells) prepared at once, each then written as its
    record, peaked 5.24 GiB above the process's level, and one alone 2.6 GiB (the workstation, 2026-12-22): every
    preparation ran beside every other. A workbook past LARGE_WORKBOOK_CELLS is prepared, and its record written (a
    second copy of it while that lasts), while no other large one is, and the cache lets go of what it pushes out
    before its preparation, not after. Contrastive: a workbook within LARGE_WORKBOOK_CELLS is prepared while a large
    preparation runs and lets go of nothing first; a request waiting its turn gives up when its budget is spent."""
    import threading
    import engine.program.answer as answer
    import engine.request_deadline as request_deadline
    from engine.tables import normalize_tables

    def workbook(name, rows):
        tables = normalize_tables([{"name": name, "columns": ["Order", "Amount"], "rows": [[str(at), "1"] for at in range(rows)]}])
        return tables, prepared.workbook_key([table["grid"] for table in tables])[1]

    (small, small_cells), (large, large_cells), (other, other_cells) = workbook("small", 1), workbook("large", 4), workbook("other", 5)
    assert small_cells < large_cells < other_cells
    inside, most_inside, kept_on_entry, lock = [], [0], {}, threading.Lock()
    entered = {name: threading.Event() for name in ("small", "large", "other", "record", "again")}
    release = {name: threading.Event() for name in ("small", "large", "other", "record", "again")}

    def heavy(name):
        with lock:
            inside.append(name)
            most_inside[0] = max(most_inside[0], len([one for one in inside if one != "small"]))
            kept_on_entry[name] = list(prepared._WORKBOOKS)
        entered[name].set()
        release[name].wait(5)
        with lock:
            inside.remove(name)
        return f"{name} prepared"

    def ask(tables):
        return lambda: prepared.prepared_workbook(tables)

    with patch.object(answer, "prepare", lambda workbook: heavy(threading.current_thread().name)), \
            patch.object(prepared, "workbook_blob", lambda kept: heavy("record") and None), \
            patch.object(prepared, "LARGE_WORKBOOK_CELLS", small_cells), \
            patch.object(prepared, "WORKBOOK_CACHE_CELLS", large_cells + other_cells - 1), \
            patch.dict(prepared._WORKBOOKS, clear=True):
        prepared._keep_workbook("kept before", "its preparation", other_cells)
        threads = {name: threading.Thread(target=ask(tables), name=name) for name, tables in (("large", large), ("other", other), ("small", small))}
        threads["record"] = threading.Thread(target=lambda: prepared._store_workbook("conversation", "record", "version", "kept", large_cells))
        threads["large"].start()
        assert entered["large"].wait(5)
        assert kept_on_entry["large"] == [], "the cache makes room before a large workbook is prepared"
        threads["other"].start(); threads["record"].start(); threads["small"].start()
        assert entered["small"].wait(5), "a small workbook is prepared while a large one is"
        release["small"].set(); threads["small"].join(5)
        assert not threads["small"].is_alive()
        time.sleep(0.3)
        assert not entered["other"].is_set() and not entered["record"].is_set(), "a second large workbook waits its turn"
        for name in ("large", "other", "record"):
            release[name].set()
        for thread in threads.values():
            thread.join(10)
        assert not any(thread.is_alive() for thread in threads.values())
        assert entered["other"].is_set() and entered["record"].is_set() and most_inside[0] == 1, most_inside

        with prepared._WORKBOOKS_LOCK:
            prepared._WORKBOOKS.clear()
        prepared._keep_workbook("kept before", "its preparation", large_cells + other_cells - 1)
        release["again"].set()
        again = threading.Thread(name="again", target=ask(normalize_tables(
            [{"name": "again", "columns": ["Order", "Amount"], "rows": [["another", "2"]]}])))
        again.start(); again.join(5)
        assert kept_on_entry["again"] == ["kept before"], "a small workbook lets go of nothing before it is kept"

        assert prepared._LARGE_WORKBOOK.acquire(timeout=1)
        token = request_deadline.begin(0.2)
        try:
            with prepared._one_large(large_cells):
                raise AssertionError("the turn was taken while another held it")
        except request_deadline.RequestTimedOut:
            pass
        finally:
            request_deadline.end(token)
            prepared._LARGE_WORKBOOK.release()
        with prepared._one_large(small_cells) as large_one:
            assert large_one is False
    assert not prepared._PREPARING and not prepared._LARGE_WORKBOOK.locked()


def test_a_workbooks_key_is_hashed_a_piece_at_a_time_as_it_was():
    """The workbook's key (workbook_key) hashed the whole workbook written as one JSON text and that text's UTF-8 bytes,
    both held at once: 0.12 GB for the first 60,000 rows of DataBench test's 068_WorldBank_Awards, 0.5 GB for its 4.8
    million cells (2026-12-21). It is hashed a piece at a time (_workbook_json): the same key for every
    workbook, its rows across pieces, its texts in any script, numbers, blanks and values JSON writes as text; and no
    text of the whole workbook is held."""
    import hashlib
    import json
    import tracemalloc
    from datetime import date
    from decimal import Decimal

    def whole(tabs):      # the key as it was computed
        return hashlib.sha256(json.dumps(tabs, default=str, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()

    long_rows = [["Région", "Amount", "Day"]] + [[f"név {at} ☃ \"q\"", at * 0.5, date(2024, 1, 1 + at % 28)] for at in range(prepared.KEY_ROWS * 2 + 7)]
    books = [
        [{"name": "Sheet1", "rows": long_rows}],
        [{"rowIndents": [[1, 2], [3, 4]], "name": "a", "rows": [["x", None, float("nan")], [], [Decimal("1.50"), True, -0.0]]},
         {"name": "b", "rows": []}, {"name": "c", "units": {"2": "USD"}}],
        [{"name": "d", "rows": [[1]] * prepared.KEY_ROWS}, {"name": "e", "rows": [[2]] * (prepared.KEY_ROWS + 1)}],
        [],
    ]
    for tabs in books:
        assert prepared.workbook_key(tabs)[0] == whole(tabs), tabs[:1]
    # contrastive: a cell moved across the pieces' edge is another workbook
    moved = [{"name": "Sheet1", "rows": long_rows[:prepared.KEY_ROWS] + [long_rows[prepared.KEY_ROWS + 1], long_rows[prepared.KEY_ROWS]] + long_rows[prepared.KEY_ROWS + 2:]}]
    assert prepared.workbook_key(moved)[0] != prepared.workbook_key(books[0])[0]
    # negative: no text of the whole workbook is held while its key is hashed
    big = [{"name": "Big", "rows": [[f"cell {row} {col}" for col in range(8)] for row in range(20000)]}]
    size = len(json.dumps(big, ensure_ascii=False, separators=(",", ":")))
    with patch.dict(prepared._GRID_KEYS, clear=True):
        tracemalloc.start()
        try:
            prepared.workbook_key(big)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    assert peak < size / 4, (peak, size)


def test_a_workbooks_key_is_kept_while_its_grids_live_and_holds_none_of_them():
    """The key's memo (workbook_key) held every grid it hashed, so that its id could not be reused: a workbook past the
    server's parse cache is parsed anew for every question, so every question left its grid in memory, up to 64
    (DataBench test's 068_WorldBank_Awards: 4.8 million cells, 2026-12-21). It refers to the grids weakly: grids the
    parse cache keeps are hashed once for every request that reads them, and a grid let go is held by no one.
    Contrastive: a grid that is no Grid is hashed every time; negative: equal grids of another parse are the same
    workbook, and a memo whose grid is gone is not read for another grid at its id."""
    import gc
    import weakref
    import engine.program.answer as answer
    from engine.tables import Grid, normalize_tables

    hashed = []
    real_json = prepared._workbook_json

    def counted(tabs):          # a hash computed (a memo's hit computes none)
        hashed.append(len(tabs))
        return real_json(tabs)

    def parse():
        return normalize_tables([{"name": "orders", "columns": ["Order", "Amount"], "rows": [["a", "1"], ["b", "2"]]}])

    def request(tables):        # one request's reads of its workbook: the compose probe's and the delegate's
        database = prepared.RequestDatabase()
        token = prepared._DATABASE.set(database)
        try:
            return prepared.prepared_workbook(tables), prepared.prepared_workbook(tables)
        finally:
            prepared._DATABASE.reset(token)
            database.close()

    with patch.object(answer, "prepare", lambda workbook: object()), patch.dict(prepared._WORKBOOKS, clear=True), \
            patch.object(prepared, "WORKBOOK_CACHE_CELLS", 1), patch.object(prepared, "_workbook_json", counted):
        tables = parse()
        grid = tables[0]["grid"]
        assert isinstance(grid, Grid), type(grid)
        gone = weakref.ref(grid)
        first = request(tables)
        request(tables)                                  # another question on the parse the cache keeps
        assert hashed == [1], f"the grids the parse cache keeps were hashed {len(hashed)} times over two requests"
        same = request(parse())                          # another parse of the same sheet: the same workbook
        assert len(hashed) == 2 and same[0][0] == first[0][0], (hashed, same[0][0], first[0][0])
        del tables, grid
        gc.collect()
        assert gone() is None, "a grid is held after its request"
        grid = parse()[0]["grid"]
        plain = [dict(grid)]
        assert prepared.workbook_key(plain) == prepared.workbook_key(plain) and len(hashed) == 4, \
            "a grid that is no Grid is hashed every time"
        other = Grid(name="other", rows=[])
        prepared._GRID_KEYS[(id(grid),)] = ((weakref.ref(other),), "another grid's key", 0)
        assert prepared.workbook_key([grid])[0] == first[0][0], "the memo of another grid at this grid's id was read"
        del prepared._GRID_KEYS[(id(grid),)]


def test_a_workbook_prepared_again_in_one_process_is_counted_on_its_timing_line():
    """B1 (the Accuracy review, 2026-12-17): TripAdvisor's first question counted two compiles (program_compile_n = 2), and
    whether the same content was being prepared twice could not be read from the [timing] line. A content this process
    prepared before, its result since let go from the cache, counts prepare_workbook_again; its first preparation and
    another content's count nothing."""
    import engine.program.answer as answer
    from engine import request_timing
    from engine.tables import normalize_tables

    tables = normalize_tables([{"name": "orders", "columns": ["Order", "Amount"], "rows": [["a", "1"], ["b", "2"]]}])
    other = normalize_tables([{"name": "orders", "columns": ["Order", "Amount"], "rows": [["c", "3"]]}])

    def counted(tables):
        token = request_timing.begin("test-prepared-again")
        try:
            prepared.prepared_workbook(tables)
            return request_timing._CTX.get().counters.get("prepare_workbook_again", 0)
        finally:
            request_timing.end(token)

    with patch.object(answer, "prepare", lambda workbook: object()), patch.dict(prepared._WORKBOOKS, clear=True), \
            patch.dict(getattr(prepared, "_PREPARED_KEYS", {}), clear=True):
        assert counted(tables) == 0, "its first preparation"
        assert counted(tables) == 0, "read from the cache: no preparation"
        prepared._WORKBOOKS.clear()                                       # the cache let it go
        assert counted(tables) == 1, "the same content prepared again"
        assert counted(other) == 0, "another content's first preparation"


def test_an_upload_keeps_its_vectors_beside_its_tables_preparation():
    """The 2 MB childcare file's sync kept its workbook's vectors (14.4 s, 11 s of it the compile) and only then
    prepared its table (44.7 s): its question, asked 30 s after the file's pick, waited 28 s for the rest (release
    85ef338f, 2026-12-12). A question reads through its tables' links and waits for both, so the sync (prepare_sheets)
    keeps the vectors in a thread of its own, at background priority, beside the tables' preparation, and returns when
    both are done."""
    import threading

    from engine.compute import BACKGROUND, priority

    done, tables_began = [], threading.Event()

    class Resolver:
        def ingest(self, tables):
            return tables, []

        def end_request(self):
            done.append("ended")

    class Preparations:
        def get(self, resolver, table, conversation):
            tables_began.set()
            done.append(("table", table["name"], conversation))

    def keep(norm, conversation):
        done.append(("vectors", len(norm), conversation, priority() == BACKGROUND))
        # The tables' preparation begins while the vectors are kept: one after the other, it never would.
        done.append("vectors kept beside the tables" if tables_began.wait(5) else "vectors kept alone")

    tables = [{"name": "sites", "columns": ["Site"], "rows": [["A"]]}, {"name": "meals", "columns": ["Meals"], "rows": [[1]]}]
    with patch.object(prepared, "keep_sheet_vectors", keep), patch.object(prepared, "preparations", Preparations):
        prepared.prepare_sheets(Resolver(), tables, "conv-1")
    assert ("vectors", 2, "conv-1", True) in done and "vectors kept beside the tables" in done, done
    assert [step for step in done if isinstance(step, tuple) and step[0] == "table"] == [
        ("table", "sites", "conv-1"), ("table", "meals", "conv-1")], done
    assert done[-1] == "ended" and done.index("vectors kept beside the tables") < done.index("ended"), done
    assert not prepared._KEEPING_VECTORS


def test_a_question_starts_its_tables_preparations_beside_its_first_steps():
    """The hospital report's tables were prepared only when the question's links were first read, after the workbook's
    compile, its dates call and the probe: its first answer took 185 s at an instance's speed and ran past the chat's
    180 s wait on production (2026-12-02). A question starts its tables' preparations (no vectors: its own reading
    encodes those) before its own first steps, in a thread, and its links wait for them."""
    from engine.knowledge import KnowledgeReasoner
    from engine.tables import PROGRAM_MODEL

    done = []

    class Resolver:
        def ingest(self, tables):
            return tables, []

        def end_request(self):
            done.append("ended")

    class Preparations:
        def get(self, resolver, table, conversation):
            done.append(("table", table["name"], conversation))

    tables = [{"name": "sites", "columns": ["Site"], "rows": [["A"]]}]
    with patch.object(prepared, "keep_sheet_vectors", lambda norm, conversation: done.append("vectors")), \
            patch.object(prepared, "preparations", Preparations):
        prepared.prepare_sheets(Resolver(), tables, "conv-1", vectors=False)
    assert done == [("table", "sites", "conv-1"), "ended"], done

    order = []

    class World:
        def begin_request(self):
            pass

        def link_request(self, as_of, explicit_fks):
            order.append("links registered")

        def begin_typing(self):
            pass

        def take_typing(self):
            return []

        def serve(self, tables, question, **kwargs):
            order.append("first steps")
            return {"model": PROGRAM_MODEL, "result": {"columns": ["n"], "rows": [[1]]}}

    reasoner = KnowledgeReasoner.__new__(KnowledgeReasoner)
    reasoner.qw = World()
    started = lambda resolver, tables, conversation, vectors=True: order.append(("preparations", vectors))
    with patch.object(prepared, "prepare_sheets_in_background", started), \
            patch.object(KnowledgeReasoner, "_tag_present", lambda self, res, question, tables: res), \
            patch.object(KnowledgeReasoner, "_verify_calculations", lambda self, res, tables, question, fks: res):
        reasoner._serve(tables, "how many sites", "user")
    assert order == ["links registered", ("preparations", False), "first steps"], order


def test_a_prefetch_reads_the_question_as_the_requests_probe_will():
    """The chat service sends the person's typed question ahead of its model's query (engine/server.py start_prefetch).
    The prefetch takes the request's first steps (its links, its tables' preparations started in the background) and
    reads the question as the request's probe will (engine/decomposition.py search_probe), on a request database naming
    the tab in view, so the query in the same words finds the reading the process kept."""
    from types import SimpleNamespace

    import engine.decomposition as decomposition
    from engine.knowledge import KnowledgeReasoner

    order = []

    class World:
        def begin_request(self):
            order.append("began")

        def link_request(self, as_of, explicit_fks):
            order.append(("links registered", explicit_fks))

    reasoner = KnowledgeReasoner.__new__(KnowledgeReasoner)
    reasoner.qw = World()
    tables = [{"name": "sites", "columns": ["Site"], "rows": [["A"]]}]
    started = lambda resolver, tables_, conversation, vectors=True: order.append(("preparations", vectors))

    def probe(planner, tables_, question):
        order.append(("probe", planner is reasoner.qw, tables_ is tables, question, prepared.current_database().active_sheet))

    with patch.object(prepared, "prepare_sheets_in_background", started), \
            patch.object(prepared, "knowledge", lambda: SimpleNamespace(base=lambda: None)), \
            patch.object(decomposition, "search_probe", probe):
        reasoner.prefetch(tables, "how many sites", active_sheet="sites")
    assert order == ["began", ("links registered", ()), ("preparations", False),
                     ("probe", True, True, "how many sites", "sites")], order
    assert prepared.current_database() is None, "the prefetch's database is closed with it"


def test_a_background_preparation_prints_its_own_timing_line():
    """The background preparation ran in a thread, which starts in a context of its own, so the spans of its typing,
    its Decisions calls, its key head and its words reached no collector: 91 production questions waited on one from
    2026-12-03 to 12-09, 1,354 s in all, and the time could not be split. The worker prints one ``[timing] prepare``
    line with its spans, under the starting request's id and a suffix, and none of its spans reach that request's
    own line. The line carries no table name and no cell."""
    import io
    from contextlib import redirect_stdout

    from engine import request_timing

    class Resolver:
        def ingest(self, tables):
            return tables, []

        def prepare_table(self, table):
            with request_timing.span("typing"):            # the typed column head's span (engine/kb_columns.py)
                time.sleep(0.01)
            return {}

        def end_request(self):
            pass

    class Knowledge:
        def versions(self):
            return "world", "entity"

    tables = [{"name": "secret_sites", "columns": ["Site"], "rows": [["Acme Hospital"]]}]
    out = io.StringIO()
    token = request_timing.begin("turn9_0")
    try:
        with patch.object(prepared, "knowledge", Knowledge), \
                patch.object(prepared, "preparations", lambda cache=prepared.Preparations(): cache), \
                redirect_stdout(out):
            prepared.prepare_sheets_in_background(Resolver(), tables, None, vectors=False).join(timeout=60)
        question_spans = request_timing.snapshot()
    finally:
        request_timing.end(token)

    lines = [line for line in out.getvalue().splitlines() if line.startswith("[timing] prepare ")]
    assert len(lines) == 1, out.getvalue()
    fields = dict(part.split("=", 1) for part in lines[0].split()[2:])
    assert fields["rid"] == "turn9_0-prepare", fields
    assert fields["tables"] == "1" and fields["vectors"] == "0" and "error" not in fields, fields
    assert int(fields["prepare_table_ms"]) >= int(fields["typing_ms"]) >= 9, fields
    assert fields["prepared_computed"] == "1", fields
    assert "prepare_table_ms" not in question_spans and "typing_ms" not in question_spans, question_spans
    assert "secret_sites" not in lines[0] and "Acme" not in lines[0], lines[0]


def test_a_new_chat_with_the_same_sheets_reads_their_kept_preparation():
    """A preparation is kept under its content's key, but it was read only under the conversation that made it: the
    same sheets opened in a new chat were prepared again, the 2 MB file's 70 to 147 s each time (2026-12-11). A record
    is read from the conversation's own, else from the newest another conversation of its owner keeps; never from
    another owner's."""
    statements = []

    class Cursor:
        def execute(self, statement, params=None):
            statements.append((statement, params))

        def fetchall(self):
            return [("k" * 64, b"kept")]

    class Connection:
        def cursor(self):
            return Cursor()

        def commit(self):
            pass

        def close(self):
            pass

    cid = "c_" + "5" * 32
    with patch("engine.pg._pg", return_value=Connection()):
        assert prepared.read_stored_records(cid, ["k" * 64], "v") == {"k" * 64: b"kept"}
        assert prepared.read_stored_records(None, ["k" * 64], "v") == {}
    (statement, params), = statements
    assert statement.startswith('SELECT DISTINCT ON (kept.table_key) kept.table_key, kept.record FROM "chat"."prepared_table" kept')
    assert ('JOIN "chat"."user_conversation" theirs ON theirs.user_id = mine.user_id '
            'WHERE mine.conversation_id = %s') in statement, "the owner's other conversations, and only theirs"
    assert statement.endswith('ORDER BY kept.table_key, (kept.conversation_id = %s) DESC, kept.prepared_at DESC')
    assert params == (["k" * 64], "v", cid, cid, cid)


def test_a_served_reading_is_made_once_and_waited_for_by_the_same_question():
    """The chat service's model round and the engine ran one after the other (1.9 s and 2.3 s at the median,
    2026-12-01 to 12-07); the service now starts the engine on the typed question beside the round, and the round's
    query, in the same words, must find that reading instead of making it again. A served reading is kept by the process
    under the workbook's identity, the question and the tab in view; a request asking it while it is made waits for it;
    one made while a Decisions call went unanswered is not kept. A scratch database (an evaluator, a test) keeps none."""
    import threading
    import engine.llm as llm

    prepared._READINGS.clear()
    made, started, release = [], threading.Event(), threading.Event()

    def reading(value):
        def compute():
            made.append(value)
            started.set()
            release.wait(10)
            return value
        return compute

    got = []
    first = threading.Thread(target=lambda: got.append(prepared.kept_reading(("wb", "total sales", None), reading("a"))))
    first.start()
    assert started.wait(10)
    second = threading.Thread(target=lambda: got.append(prepared.kept_reading(("wb", "total sales", None), reading("b"))))
    second.start()
    time.sleep(0.1)
    release.set()
    first.join(10)
    second.join(10)
    assert got == ["a", "a"] and made == ["a"], (got, made)
    assert prepared.kept_reading(("wb", "total sales", "Orders"), lambda: "tab") == "tab", "another tab, another reading"

    def unanswered_reading():
        with llm._UNANSWERED_LOCK:
            llm._UNANSWERED[0] += 1
        return "short"

    assert prepared.kept_reading(("wb", "count", None), unanswered_reading) == "short"
    assert prepared.kept_reading(("wb", "count", None), lambda: "whole") == "whole", "a short reading is not kept"

    scratch = RequestDatabase()
    try:
        assert not scratch.served
        assert scratch.answered("wb", "total sales", lambda: "own") == "own", "a scratch database keeps nothing"
    finally:
        scratch.close()
    prepared._READINGS.clear()



def test_held_word_vectors_are_of_the_deployments_one_source():
    """A request database holds the vectors of its text cells (input_words) and reads them again rather than encode
    them. A vector of the same width was read as the deployment's though the source had changed under it: Gemini
    Embedding 2 asked under another task, or reading fewer characters of a text, answers vectors of the same width
    that do not compare with the source's. The source the vectors are of is held beside them (vector_identity: the
    model, the width, how a text is asked), and under another every held vector is encoded again; the stored sheet
    vectors are versioned by it too."""
    from engine import config, llm
    database = RequestDatabase(None)
    calls = []

    def encoder(texts):
        calls.append(list(texts))
        rows = np.ones((len(texts), config.VECTORS_DIMENSIONS), np.float32)
        return rows / np.linalg.norm(rows, axis=1, keepdims=True)

    held = prepared.WORD_ENCODER, llm.EMBED_TASK, llm.EMBED_CHARACTERS, config.VECTORS
    try:
        prepared.WORD_ENCODER, config.VECTORS = encoder, "gemini-embedding-2"
        before = prepared.vectors_version()
        assert database.word_vectors(["Ohio", "Iowa", "Ohio"]).shape == (3, config.VECTORS_DIMENSIONS)
        database.word_vectors(["Iowa"])
        assert calls == [["Ohio", "Iowa"]], "a held vector is read, not encoded"
        llm.EMBED_TASK = "task: search result | query: "
        database.word_vectors(["Iowa"])
        assert calls[-1] == ["Iowa"], "the same width under another task: encoded again"
        assert prepared.vectors_version() != before
        database.word_vectors(["Ohio"])
        assert calls[-1] == ["Ohio"], "every vector the other source encoded is encoded again"
        database.word_vectors(["Ohio", "Iowa"])
        assert len(calls) == 3
        llm.EMBED_CHARACTERS = 256
        database.word_vectors(["Ohio"])
        assert calls[-1] == ["Ohio"], "reading fewer characters of a text is another source"
    finally:
        prepared.WORD_ENCODER, llm.EMBED_TASK, llm.EMBED_CHARACTERS, config.VECTORS = held
        database.close()

TESTS = [
    test_held_word_vectors_are_of_the_deployments_one_source,
    test_a_prefetch_reads_the_question_as_the_requests_probe_will,
    test_a_question_starts_its_tables_preparations_beside_its_first_steps,
    test_a_background_preparation_prints_its_own_timing_line,
    test_a_workbook_is_prepared_once_while_requests_wait_for_it,
    test_a_workbook_past_the_cache_is_prepared_once_for_every_request_waiting_on_it_and_once_a_request,
    test_two_workbooks_at_the_cell_limit_are_kept,
    test_a_workbook_is_kept_with_its_connected_forms_and_let_go_with_them,
    test_large_workbooks_are_prepared_and_written_one_at_a_time_and_a_small_one_waits_for_nothing,
    test_a_workbooks_key_is_hashed_a_piece_at_a_time_as_it_was,
    test_a_workbooks_key_is_kept_while_its_grids_live_and_holds_none_of_them,
    test_a_workbook_prepared_again_in_one_process_is_counted_on_its_timing_line,
    test_a_decimal_result_compares_with_an_untyped_number,
    test_every_value_is_held_exactly_as_the_planner_types_it,
    test_large_identifier_and_scientific_decimal_use_exact_storage,
    test_an_unchanged_table_is_loaded_once_and_a_changed_one_replaced,
    test_text_folds_case_in_every_alphabet,
    test_the_retrys_query_leaves_the_requests_deadline_armed,
    test_a_statement_ends_at_the_requests_deadline,
    test_a_tables_identity_ignores_the_columns_a_dataset_op_synthesizes,
    test_a_mapping_is_one_table_per_column_listed_in_the_catalog,
    test_a_preparations_entities_are_held_once_with_every_row,
    test_a_questions_country_never_chooses_a_cells_city,
    test_a_conversion_holds_one_rate_row_per_currency_and_day,
    test_a_preparation_round_trips_through_its_stored_form,
    test_a_synced_sheets_vectors_are_kept_once_and_read_by_a_question_on_any_instance,
    test_a_changed_upload_encodes_only_the_texts_new_to_it,
    test_a_question_keeps_the_vectors_no_record_keeps_at_this_version,
    test_a_record_another_instance_is_computing_is_waited_for_not_computed_again,
    test_a_question_waits_for_the_vectors_another_instance_keeps,
    test_a_prepared_workbook_is_read_by_another_instance_not_prepared_again,
    test_a_preparations_version_moves_only_with_what_a_preparation_reads,
    test_an_upload_keeps_its_vectors_beside_its_tables_preparation,
    test_a_new_chat_with_the_same_sheets_reads_their_kept_preparation,
    test_a_served_reading_is_made_once_and_waited_for_by_the_same_question,
]


def main():
    failures = 0
    for test in TESTS:
        try:
            test()
            print(f"  ok   {test.__name__}")
        except Exception as error:                         # noqa: BLE001 - report every test
            failures += 1
            print(f"  FAIL {test.__name__}: {type(error).__name__}: {error}")
    print(f"{len(TESTS) - failures}/{len(TESTS)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
