"""Hermetic tests for /api/dimension: the SQL datatype readout of one table (engine/dimension.py).

A fake knowledgebase reader stands in for the typed column head and word vectors (engine/kb_columns.py
KbColumns); where the bundle holds the head the readout must never reach an outside model, so the Decisions API's entry
points raise if called. Where it holds none (Gemini Embedding 2's bundle) a column's type is the one the Decisions API
names (KbColumns.named), as serving's preparation reads it.
"""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import engine.kb_columns as kb
import engine.llm as llm
from engine import dimension as dimension_module

P = 0
F = 0


def ok(condition, message):
    global P, F
    if condition:
        P += 1
        print(f"  PASS  {message}")
    else:
        F += 1
        print(f"  FAIL  {message}")


class _Reader:
    """KbColumns as the readout reads it: the head's table by header, and a cell's nearest word when it is one of a
    table's words. Serving's own share and cell match ask the Decisions API: here they fail the test if called."""

    head = True                     # the typed column head is in the bundle (bge-m3's)

    def __init__(self, named, words):
        self.by_header, self.words, self.read = named, words, []

    def tables(self, header_cells):
        self.read.extend(header for header, _cells in header_cells)
        return [self.by_header.get(header, (None, 0.9)) for header, _cells in header_cells]

    def candidates(self, header_cells):
        return [[found] if found[0] else [] for found in self.tables(header_cells)]

    def listings(self, header_cells):
        return self.candidates(header_cells)

    def nearest(self, cells, table):
        return {cell: (cell, 1.0) for cell in cells if cell in self.words.get(table, ())}

    def shares(self, columns):
        raise AssertionError("the readout read serving's share, which asks the Decisions API")

    def match(self, cells, table):
        raise AssertionError("the readout matched cells through the Decisions API")


def _no_outside_model(*_args, **_kwargs):
    raise AssertionError("the readout asked an outside model")


class _Installed:
    """The fake reader installed as the process's KbColumns, the Decisions API's entry points made to fail."""

    def __init__(self, reader):
        self.reader = reader

    def __enter__(self):
        self.held = (dimension_module.kb_columns, llm.decide, kb.decide_columns)
        dimension_module.kb_columns = lambda: self.reader
        llm.decide = kb.decide_columns = _no_outside_model
        return self.reader

    def __exit__(self, *exc):
        dimension_module.kb_columns, llm.decide, kb.decide_columns = self.held


COUNTIES = ["Adair County, Kentucky", "Abbeville County, South Carolina", "Gila County, Arizona", "Nez Perce County, Idaho"]
TABLE = {"name": "sales",
         "columns": ["Order", "City", "Amount", "Day", "County", "Paid"],
         "rows": [["ORD1001", "Paris", 12, "2026-01-05", COUNTIES[0], "true"],
                  ["ORD1002", "Lyon", "13.50", "2026-01-06", COUNTIES[1], "false"],
                  ["ORD1003", "Paris", None, "2026-01-07 10:30:00", COUNTIES[2], "true"],
                  ["ORD1004", "Nice", "7", "2026-01-08", COUNTIES[3], ""]]}


def test_a_columns_sql_type_is_its_cells_majority_beside_each_types_share():
    """Each cell's base type is its SQL type by parser; a column's is the family most of its filled cells are in,
    widened to hold them all, beside the share of each; an empty cell has none. A column of numbers, dates or booleans is never read for a
    knowledgebase type, and the head reads only the columns that can name entities."""
    reader = _Reader({"City": ("city", 0.97), "County": ("county", 0.9)}, {"state": {"Kentucky", "South Carolina", "Arizona", "Idaho"}})
    with _Installed(reader):
        readout = dimension_module.DimensionModel().analyze(TABLE)
    columns = {column["name"]: column for column in readout["columns"]}
    ok(readout["table"] == "sales" and [column["name"] for column in readout["columns"]] == TABLE["columns"],
       "every column, in the table's order")
    ok(columns["Amount"]["sql_type"] == "NUMERIC" and columns["Amount"]["sql_types"]["INTEGER"] == round(2 / 3, 4)
       and columns["Amount"]["sql_types"]["NUMERIC"] == round(1 / 3, 4),
       "a column's type holds every one of its numbers (12, 13.50, 7 is NUMERIC, as SQL widens), beside its shares")
    ok(columns["Day"]["sql_type"] == "TIMESTAMP" and columns["Day"]["sql_types"]["TIMESTAMP"] == 0.25,
       "three days and one day with its time are a TIMESTAMP column")
    ok(columns["Paid"]["sql_type"] == "BOOLEAN" and columns["City"]["sql_type"] == "TEXT", "booleans and text")
    ok(reader.read[:2] == ["City", "County"] and not {"Order", "Amount", "Day", "Paid"} & set(reader.read),
       f"the head reads only the columns that can name entities, then a named composite column's fields (read {reader.read})")
    cells = readout["rows"][2]["cells"]
    ok([cell["sql_type"] for cell in cells] == ["TEXT", "TEXT", None, "TIMESTAMP", "TEXT", "BOOLEAN"]
       and cells[2] == {"col": "Amount", "value": "", "sql_type": None}, "each cell typed alone; an empty cell has no type")
    ok(len(readout["rows"]) == 4 and set(readout) == {"table", "columns", "rows"}, "the readout carries no other field")
    json.dumps(readout)


def test_a_surrogate_key_is_its_primary_key_and_no_knowledgebase_type():
    """A column of distinct codes is a PRIMARY KEY and is never read for a knowledgebase type; a column of repeated
    names is no key. A column of distinct amounts (12, 13.50, 7) is no key: as serving reads it, a column with no TEXT
    cell is never read for one (a readout of orders called their amounts the PRIMARY KEY, 2026-12-02)."""
    reader = _Reader({"Order": ("country", 0.99)}, {})
    with _Installed(reader):
        columns = {column["name"]: column for column in dimension_module.DimensionModel().analyze(TABLE)["columns"]}
    ok(columns["Order"]["key"] == "PRIMARY KEY" and columns["Order"]["knowledgebase_type"] is None, "a surrogate key")
    ok("Order" not in reader.read and columns["City"]["key"] is None, "a key is never read by the head; repeated names are no key")
    ok(columns["Amount"]["key"] is None and columns["Day"]["key"] is None, "distinct amounts or days are no key")


def test_a_column_the_head_names_has_that_knowledgebase_type_and_a_silent_one_none():
    """The user-defined type of a column is the knowledgebase table the head names; where the head names none, no
    other model is asked and the column has none."""
    reader = _Reader({"City": ("city", 0.97)}, {})
    with _Installed(reader):
        columns = {column["name"]: column for column in dimension_module.DimensionModel().analyze(TABLE)["columns"]}
    ok(columns["City"]["knowledgebase_type"] == "city" and columns["City"]["row_type"] is None, "the head's table")
    ok(columns["County"]["knowledgebase_type"] is None and columns["County"]["row_type"] is None,
       "a silent head: no type, no Decisions call, no row type")


def test_a_composite_column_is_a_row_type_read_by_meaning_alone():
    """A county column whose second field is a state is an SQL row type: its fields' types, each state field matched
    to the state table's words by meaning (KbColumns.nearest), never through the Decisions API."""
    reader = _Reader({"County": ("county", 0.9), "County 2": ("state", 0.99)}, {"state": {"Kentucky", "South Carolina", "Arizona", "Idaho"}})
    with _Installed(reader):
        columns = {column["name"]: column for column in dimension_module.DimensionModel().analyze(TABLE)["columns"]}
    ok(columns["County"]["knowledgebase_type"] == "county", "the column's own type")
    ok(columns["County"]["row_type"] == [{"form": "P,P", "cells": 4, "fields": [{"type": "TEXT"}, {"type": "state", "share": 1.0}]}],
       f"its row type and each field's type (got {columns['County']['row_type']})")
    unmatched = _Reader({"County": ("county", 0.9), "County 2": ("state", 0.99)}, {"state": {"Kentucky"}})
    with _Installed(unmatched):
        columns = {column["name"]: column for column in dimension_module.DimensionModel().analyze(TABLE)["columns"]}
    ok(columns["County"]["row_type"] is None, "a field under half of whose values are its type's words holds no row type")


def test_a_table_with_no_column_that_names_entities_loads_no_knowledgebase_reader():
    """A table of figures and dates is typed by parser alone: the knowledgebase readers are not loaded."""
    held = dimension_module.kb_columns
    dimension_module.kb_columns = _no_outside_model
    try:
        readout = dimension_module.DimensionModel().analyze({"name": "t", "columns": ["Day", "Amount"],
                                                             "rows": [["2026-01-05", 1], ["2026-01-06", 2.5]]})
    finally:
        dimension_module.kb_columns = held
    ok([(column["sql_type"], column["knowledgebase_type"]) for column in readout["columns"]] == [("DATE", None), ("NUMERIC", None)],
       "typed by parser, no reader loaded")


def test_dimension_requests_run_side_by_side():
    """The dimension route queued behind every question on one process-wide lock and answered 503
    "busy" after 15 s. Requests now run in parallel: two requests meet inside the readout at once,
    which a lock between them would make impossible."""
    import threading
    from engine import server

    sent = []
    meet = threading.Barrier(2, timeout=5)

    def analyze(_table):
        meet.wait()                                   # returns only once both requests are inside
        return {"columns": []}

    def handler():
        h = object.__new__(server.H)
        h.headers, h.client_address = {}, ("127.0.0.1", 0)
        h._read_json = lambda: {"data": "a,b\n1,2\n", "table": "t", "mode": "analyze"}
        h._send = lambda code, body, *args, **kwargs: sent.append((code, json.loads(body)))
        return h

    originals = (server._verify_principal, server.DIM_RATE, server.DIM_MODEL)
    try:
        server._verify_principal = lambda _token, conversation=None: ("tester", "uid")
        server.DIM_RATE = SimpleNamespace(allow=lambda _key: (True, 0))
        server.DIM_MODEL = SimpleNamespace(analyze=analyze)
        workers = [threading.Thread(target=handler()._post_dimension) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(10)
    finally:
        server._verify_principal, server.DIM_RATE, server.DIM_MODEL = originals
    ok(sent == [(200, {"columns": []})] * 2,
       f"two dimension requests are served at the same time (got {sent})")


def test_a_columns_type_is_the_first_of_its_tables_whose_words_it_holds():
    """'City: Paris; Lyon; Nice' fires administrative territorial entity first (city's cut is high) and city under it:
    the readout names the first of its tables of which half its cells are words, city, as serving joins it; its
    likeliest table names it where none holds half its cells."""
    class Chain(_Reader):
        def candidates(self, header_cells):
            self.read.extend(header for header, _cells in header_cells)
            return [[("administrative territorial entity", 0.97), ("city", 0.3)] if header == "City" else []
                    for header, _cells in header_cells]
    reader = Chain({}, {"city": {"Paris", "Lyon", "Nice"}})
    with _Installed(reader):
        columns = {column["name"]: column for column in dimension_module.DimensionModel().analyze(TABLE)["columns"]}
    ok(columns["City"]["knowledgebase_type"] == "city", f"the first table whose words the column holds: {columns['City']}")
    reader = Chain({}, {})
    with _Installed(reader):
        columns = {column["name"]: column for column in dimension_module.DimensionModel().analyze(TABLE)["columns"]}
    ok(columns["City"]["knowledgebase_type"] == "administrative territorial entity", "none holds them: the likeliest")


def test_without_the_typed_head_a_columns_type_is_the_one_the_decisions_api_names():
    """Gemini Embedding 2's bundle holds no typed column head: each column that can name entities is typed by the
    Decisions API (KbColumns.named, one closed question for the table's columns: the named type's table, then those of
    the types under it), and the first of its tables of which half its cells are words is its type, as serving joins
    it. A column the API names nothing has none. A county column the API names an administrative territorial entity,
    whose table holds none of its cells, is typed by the table under that type that holds them (2026-12-22: a State
    column of an Australian list was named so and typed nothing, the states' table never tried)."""
    class Headless(_Reader):
        head = None

        def named(self, table_name, header_cells):
            self.asked = getattr(self, "asked", None) or (table_name, [header for header, _cells in header_cells])
            return [{"City": [("city", 0.9)], "County": [("administrative territorial entity", 0.8), ("state", 0.1)]}.get(header, [])
                    for header, _cells in header_cells]

        def listings(self, header_cells):               # a composite cell's field: listed by the API too
            return self.named("", header_cells)

        def candidates(self, header_cells):
            raise AssertionError("no head to list candidates")
    reader = Headless({}, {"city": {"Paris", "Lyon", "Nice"}, "state": set(COUNTIES)})
    with _Installed(reader):
        columns = {column["name"]: column for column in dimension_module.DimensionModel().analyze(TABLE)["columns"]}
    ok(reader.asked[0] == "sales" and "City" in reader.asked[1], f"the table's columns asked together: {reader.asked}")
    ok(columns["City"]["knowledgebase_type"] == "city", f"the type the API names: {columns['City']}")
    ok(columns["County"]["knowledgebase_type"] == "state", f"the table under the named type that holds its cells: {columns['County']}")
    ok(columns["Order"]["knowledgebase_type"] is None, f"none named, none typed: {columns['Order']}")
    reader = Headless({}, {"city": {"Paris", "Lyon", "Nice"}})
    with _Installed(reader):
        columns = {column["name"]: column for column in dimension_module.DimensionModel().analyze(TABLE)["columns"]}
    ok(columns["County"]["knowledgebase_type"] == "administrative territorial entity",
       f"no listed table holds its cells, the named type's own stands: {columns['County']}")


TESTS = [
    test_a_columns_sql_type_is_its_cells_majority_beside_each_types_share,
    test_a_surrogate_key_is_its_primary_key_and_no_knowledgebase_type,
    test_a_column_the_head_names_has_that_knowledgebase_type_and_a_silent_one_none,
    test_a_columns_type_is_the_first_of_its_tables_whose_words_it_holds,
    test_without_the_typed_head_a_columns_type_is_the_one_the_decisions_api_names,
    test_a_composite_column_is_a_row_type_read_by_meaning_alone,
    test_a_table_with_no_column_that_names_entities_loads_no_knowledgebase_reader,
    test_dimension_requests_run_side_by_side,
]


def main():
    print("[dimension] the SQL datatype readout")
    for test in TESTS:
        try:
            test()
        except Exception as error:  # noqa: BLE001 - report every failure
            ok(False, f"{test.__name__}: {type(error).__name__}: {error}")
    print(f"\ntest_dimension_model: {P} passed, {F} failed")
    sys.exit(1 if F else 0)


if __name__ == "__main__":
    main()
