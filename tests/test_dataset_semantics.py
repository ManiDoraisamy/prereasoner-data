"""Hermetic regressions for authenticated, measure-scoped dataset semantics."""
from __future__ import annotations

import sys
from unittest.mock import patch

from engine import dataset_attestation
from engine.dataset_semantics import (
    DatasetOpError,
    apply,
    effective,
    synthetic_currency_column,
    validate_ops,
    validate_replay,
)


def _tables():
    return [{"name": "responses",
             "columns": ["submitted", "name", "country", "budget"],
             "rows": [["2026-08-03", "Elena", "Germany", "15000"],
                      ["2026-08-04", "Pierre", "France", "8000"]]}]


def _set(currency="EUR", column="budget", table="responses", **metadata):
    return {"op": "set_measure_metadata", "table": table, "column": column,
            "metadata": {"currency": currency, **metadata},
            "basis": {"source": "conversation", "text": "This is in euros."}}


def _validated(*ops, tables=None):
    return validate_ops(list(ops), tables or _tables(), attested=True)


def test_valid_set_normalizes_and_binds():
    ops = _validated(_set(currency="eur"))
    assert ops[0]["metadata"]["currency"] == "EUR"
    assert ops[0]["basis"] == {
        "source": "conversation", "text": "This is in euros.", "attested": True,
    }


def test_unknown_op_table_column_and_code_are_rejected():
    tables = _tables()
    for bad in [
        {"op": "drop_rows", "table": "responses", "column": "budget",
         "basis": {"source": "conversation", "text": "quoted"}},
        _set(table="orders"),
        _set(column="revenue"),
        _set(currency="EURO"),
        _set(date_column="posted"),
    ]:
        try:
            validate_ops([bad], tables, attested=True)
            raise AssertionError(f"must reject {bad}")
        except DatasetOpError:
            pass


def test_src_data_outranks_conversation():
    tables = _tables()
    tables[0]["columns"].append("Currency Code")
    tables[0]["rows"] = [row + ["USD"] for row in tables[0]["rows"]]
    try:
        validate_ops([_set()], tables, attested=True)
        raise AssertionError("a real currency column must reject the operation")
    except DatasetOpError as exc:
        assert "outranks" in str(exc)


def test_replay_last_set_wins_and_clear_removes():
    log = _validated(_set("EUR"), _set("GBP")) + [
        {"op": "clear_measure_metadata", "table": "responses", "column": "budget"},
    ]
    assert effective(log) == {}
    log.extend(_validated(_set("CHF")))
    assert effective(log)[("responses", "budget")]["currency"] == "CHF"
    assert len(log) == 4


def test_apply_synthesizes_a_private_constant_column():
    tables = _tables()
    ops = _validated(_set(), tables=tables)
    records = apply(tables, ops)
    synth = synthetic_currency_column("budget")
    assert tables[0]["columns"][-1] == synth
    assert all(row[-1] == "EUR" for row in tables[0]["rows"])
    assert records == [{
        "table": "responses", "column": "budget", "currency": "EUR",
        "date_column": None, "currency_column": synth,
        "basis": {"source": "conversation", "text": "This is in euros.", "attested": True},
        "supplied_by": "conversation",
    }]


def test_a_stated_currency_is_the_sheets_unit_not_a_column_it_reads():
    """The own-data path reads the request's sheet: a currency the conversation states ("This is in euros") is the
    measure's unit there, never a column the sheet gains. formfacade-leads, Chrome gate 2026-11-21: the private column
    appended to the grid was read as one of the sheet's own, and "total budget from August 11 to August 15" came back
    split by it. A table that arrives without a grid gets the one it reads before the private column joins."""
    from engine.sheet import compile_workbook, workbook_from_json
    from engine.tables import table_grid

    for tables in (_tables(), [{**_tables()[0], "grid": table_grid("responses", header=_tables()[0]["columns"], rows=_tables()[0]["rows"])}]):
        before = [list(row) for row in table_grid("responses", header=tables[0]["columns"], rows=tables[0]["rows"])["rows"]]
        ops = _validated(_set(), tables=tables)
        apply(tables, ops)
        apply(tables, ops)
        grid = tables[0]["grid"]
        assert grid["rows"] == before, grid["rows"]
        assert grid["units"] == {"budget": "EUR"}, grid
        assert synthetic_currency_column("budget") in tables[0]["columns"], "the table keeps the private column the world rate joins on"
        model = compile_workbook(workbook_from_json({"name": "", "tabs": [grid]}))
        columns = [column for tab in model.tabs for table in tab.tables for column in table.columns]
        assert [column.name for column in columns] == ["submitted", "name", "country", "budget"], [c.name for c in columns]
        assert {column.name: column.unit for column in columns}["budget"] == "EUR", columns


def test_apply_is_idempotent_and_respects_clear():
    tables = _tables()
    ops = _validated(_set(), tables=tables)
    apply(tables, ops)
    width = len(tables[0]["columns"])
    apply(tables, ops)
    assert len(tables[0]["columns"]) == width
    cleared = ops + [{"op": "clear_measure_metadata", "table": "responses", "column": "budget"}]
    assert apply(_tables(), cleared) == []


def test_ops_for_absent_tables_stay_in_log_but_do_not_apply():
    ops = _validated(_set())
    other = [{"name": "orders", "columns": ["id"], "rows": [["1"]]}]
    assert apply(other, ops) == []
    assert other[0]["columns"] == ["id"]


def test_date_column_binding_survives_to_record():
    tables = _tables()
    records = apply(tables, _validated(_set(date_column="submitted"), tables=tables))
    assert records[0]["date_column"] == "submitted"
    tables[0]["rows"][0][0] = "03/08/2026"
    try:
        _validated(_set(date_column="submitted"), tables=tables)
        raise AssertionError("a non-ISO rate date must be rejected before serving")
    except DatasetOpError as exc:
        assert "ISO date" in str(exc)


def test_multiple_measures_get_distinct_private_columns():
    tables = [{"name": "sales", "columns": ["submitted", "budget", "cost"],
               "rows": [["2026-01-01", "10", "20"]]}]
    ops = validate_ops([
        _set("EUR", table="sales", column="budget"),
        _set("GBP", table="sales", column="cost"),
    ], tables, attested=True)
    records = apply(tables, ops)
    expected = [synthetic_currency_column("budget"), synthetic_currency_column("cost")]
    assert tables[0]["columns"][-2:] == expected
    assert tables[0]["rows"][0][-2:] == ["EUR", "GBP"]
    assert {row["currency_column"] for row in records} == set(expected)


def test_unsupported_currency_and_non_monetary_measure_are_rejected():
    try:
        validate_ops([_set("ZZZ")], _tables(), attested=True)
        raise AssertionError("unsupported ISO code must be rejected")
    except DatasetOpError:
        pass
    try:
        validate_ops([_set()], [{"name": "responses", "columns": ["budget"],
                                 "rows": [["not a number"]]}], attested=True)
        raise AssertionError("a monetary-looking column with nonnumeric values must be rejected")
    except DatasetOpError:
        pass
    try:
        validate_ops([_set(column="employees")], [{"name": "responses",
                     "columns": ["employees"], "rows": [[10]]}], attested=True)
        raise AssertionError("non-monetary column must be rejected")
    except DatasetOpError:
        pass


def test_direct_request_and_missing_basis_are_rejected():
    try:
        validate_ops([_set()], _tables())
        raise AssertionError("a direct client cannot mint trusted dataset metadata")
    except DatasetOpError as exc:
        assert "authenticated chat service" in str(exc)
    op = _set()
    del op["basis"]
    try:
        validate_ops([op], _tables(), attested=True)
        raise AssertionError("an attested transport still requires a user quote")
    except DatasetOpError as exc:
        assert "basis" in str(exc)


def test_legacy_persisted_set_requires_restatement():
    legacy = _set()
    assert effective([legacy]) == {}
    try:
        validate_replay([legacy], _tables())
        raise AssertionError("an applicable legacy claim must request an authenticated restatement")
    except DatasetOpError as exc:
        assert "restate" in str(exc)


def test_clear_allows_replacement_sheet_while_active_claim_is_rechecked():
    claim = _validated(_set())[0]
    replacement = _tables()
    replacement[0]["columns"].append("currency")
    replacement[0]["rows"] = [row + ["USD"] for row in replacement[0]["rows"]]
    try:
        validate_replay([claim], replacement)
        raise AssertionError("an active claim must not shadow an uploaded currency source")
    except DatasetOpError as exc:
        assert "outranks" in str(exc)
    cleared = [claim, {"op": "clear_measure_metadata", "table": "responses", "column": "budget"}]
    assert validate_replay(cleared, replacement) == cleared


def test_world_rate_binding_uses_claimed_measure_and_date():
    from engine.knowledge_tables import KnowledgeTableQuery
    query = KnowledgeTableQuery.__new__(KnowledgeTableQuery)
    query.words = {"exchange_rate": {"columns": ["currency_code", "date", "rate_to_usd"]}}
    synth = synthetic_currency_column("budget")
    schema = [
        {"table": "responses", "name": synth, "is_date": False},
        {"table": "responses", "name": "submitted", "is_date": True},
        {"table": "responses", "name": "paid_at", "is_date": True},
    ]
    binding = query._world_rate_binding(
        "total budget in USD", ("SUM", "responses", "budget"), schema,
        [{"table": "responses", "column": "budget", "currency": "EUR",
          "currency_column": synth, "date_column": "paid_at"}],
    )
    assert binding["ccy_col"] == synth
    assert binding["date_col"] == "paid_at"


def test_unclaimed_measure_cannot_inherit_another_measures_currency():
    from engine.knowledge_tables import KnowledgeTableQuery
    query = KnowledgeTableQuery.__new__(KnowledgeTableQuery)
    query.words = {"exchange_rate": {"columns": ["currency_code", "date", "rate_to_usd"]}}
    synth = synthetic_currency_column("budget")
    schema = [
        {"table": "responses", "name": synth, "is_date": False},
        {"table": "responses", "name": "submitted", "is_date": True},
    ]
    assert query._world_rate_binding(
        "total cost in USD", ("SUM", "responses", "cost"), schema,
        [{"table": "responses", "column": "budget", "currency": "EUR",
          "currency_column": synth, "date_column": "submitted"}],
    ) is None


def test_orchestrator_attests_only_current_user_quotes():
    op = _set()
    verified, trusted = dataset_attestation.verify_quotes([op], "This is in euros.", [])
    assert trusted is True and "verified" not in verified[0]["basis"]
    forged, trusted = dataset_attestation.verify_quotes(
        [op], "convert this", [{"role": "user", "content": "This is in euros."}],
    )
    assert trusted is False
    with patch.dict("os.environ", {"DATASET_ATTESTATION_KEY": "unit-test-secret"}):
        signature = dataset_attestation.sign("user-a", verified)
        assert dataset_attestation.verify("user-a", verified, signature)
        assert not dataset_attestation.verify("user-b", verified, signature)
        tampered = [{**verified[0], "metadata": {"currency": "GBP"}}]
        assert not dataset_attestation.verify("user-a", tampered, signature)


def test_orchestrator_binds_only_unambiguous_column_as_table_errors():
    raw = [_set(table="budget")]
    csv_tables = [{"name": "responses", "data": "name,budget\nAda,10"}]
    assert dataset_attestation.bind_unambiguous_columns(raw, csv_tables)[0]["table"] == "responses"
    # The caller's model payload is not mutated before quote verification/signing.
    assert raw[0]["table"] == "budget"

    normalized = [{"name": "responses", "columns": ["name", "budget"], "rows": []}]
    assert dataset_attestation.bind_unambiguous_columns(raw, normalized)[0]["table"] == "responses"

    ambiguous = csv_tables + [{"name": "forecasts", "data": "budget,month\n20,Sep"}]
    assert dataset_attestation.bind_unambiguous_columns(raw, ambiguous)[0]["table"] == "budget"
    valid = [_set(table="responses")]
    assert dataset_attestation.bind_unambiguous_columns(valid, csv_tables) == valid

    # The Chrome release gate caught the capitalized form: the model wrote "Budget" for both
    # fields, the exact-spelling repair missed it, and "This is in euros" became a clarify
    # ("names a table that is not uploaded: 'Budget'"). A case-only difference is the same
    # unambiguous transcription error, bound to the header's own spelling.
    capital = dataset_attestation.bind_unambiguous_columns(
        [_set(table="Budget", column="Budget")], csv_tables)[0]
    assert (capital["table"], capital["column"]) == ("responses", "budget")
    right_table = dataset_attestation.bind_unambiguous_columns(
        [_set(table="responses", column="BUDGET")], csv_tables)[0]
    assert (right_table["table"], right_table["column"]) == ("responses", "budget")
    # Still no guessing: two tables with the column, or two header columns differing only by
    # case, stay as the model wrote them for the engine's validator to reject.
    assert dataset_attestation.bind_unambiguous_columns(
        [_set(table="Budget", column="Budget")], ambiguous)[0]["table"] == "Budget"
    twins = [{"name": "responses", "data": "Budget,budget\n1,2"}]
    assert dataset_attestation.bind_unambiguous_columns(
        [_set(table="responses", column="BUDGET")], twins)[0]["column"] == "BUDGET"
    assert dataset_attestation.bind_unambiguous_columns(
        [_set(table="Revenue", column="Revenue")], csv_tables)[0]["table"] == "Revenue"


def test_synthesized_currency_column_is_never_world_routed():
    """Regression for an OBSERVED wrong answer (2026-09-08). The synthesized measure-currency column
    holds one ISO code per row; value-membership resolution matched 'EUR' to a CITY qid and built a
    world join on it, so "total budget in Germany in US dollars" filtered city.country = Germany
    against a city in Italy, matched no rows, and returned an empty SUM presented as an answer.
    Engine-internal columns are never world entities: the knowledgebase-table check never reads one."""
    import engine.kb_columns as kb_columns
    from engine.knowledge_query import KnowledgeQuery

    synth = synthetic_currency_column("budget")
    table = {"name": "responses",
             "columns": ["country", synth],
             "rows": [["Germany", "EUR"], ["France", "EUR"], ["Italy", "EUR"], ["Austria", "EUR"]]}

    read = []

    class Reader:                                     # names every column it is shown the city table, all cells matching
        def tables(self, columns):
            read.extend(header for header, _cells in columns)
            return [("city" if header == synth else "country", 0.99) for header, _cells in columns]

        def candidates(self, columns):
            return [[found] for found in self.tables(columns)]

        def shares(self, columns):
            return [1.0] * len(columns)

    query = KnowledgeQuery.__new__(KnowledgeQuery)    # no model load, no database
    query.words = {"country": {}, "city": {}}
    held = kb_columns.kb_columns
    kb_columns.kb_columns = lambda: Reader()
    try:
        routes, _typing, _entities, _heads = query._route_table(table)
    finally:
        kb_columns.kb_columns = held
    assert ("responses", synth) not in routes, f"the synthesized currency column must never be world-routed, got {routes}"
    assert synth not in read, f"the synthesized column must not even be read: {read}"
    # A genuine column in the SAME table still routes, so the guard is narrow, not a blanket skip.
    assert routes.get(("responses", "country")) == "country", f"real columns must still route, got {routes}"


def test_synthesized_currency_column_is_never_shown_as_a_world_lookup():
    """The composed host streams one "Looking up <column>" slide for each text column it grounds.
    After "This is in euros." the synthesized currency column got one too, and the chat's status line
    read "Looking up __currency_for_0af96a8ed622a394…" (Chrome gate, 2026-10-01)."""
    from types import SimpleNamespace

    from engine.knowledge_compose import ComposedKnowledgeQuery

    synth = synthetic_currency_column("budget")
    table = {"name": "responses", "columns": ["name", "budget", synth],
             "rows": [["Elena", "15000", "EUR"], ["Pierre", "8000", "EUR"], ["Ines", "9000", "EUR"]]}
    host = ComposedKnowledgeQuery.__new__(ComposedKnowledgeQuery)     # no model load, no database
    host.qw = SimpleNamespace(route=lambda table: {}, _database=lambda: None)
    shown = []
    host._emit_unconnected_slide = lambda table, column, index: shown.append(column)

    assert host._world_lookup([table]) is None
    assert synth not in shown, f"the synthesized currency column must never get a lookup slide: {shown}"
    # The user's own text column in the same table still gets its slide: the guard is narrow.
    assert shown == ["name"], f"real text columns must still be shown, got {shown}"


TESTS = [
    test_a_stated_currency_is_the_sheets_unit_not_a_column_it_reads,
    test_synthesized_currency_column_is_never_world_routed,
    test_synthesized_currency_column_is_never_shown_as_a_world_lookup,
    test_valid_set_normalizes_and_binds,
    test_unknown_op_table_column_and_code_are_rejected,
    test_src_data_outranks_conversation,
    test_replay_last_set_wins_and_clear_removes,
    test_apply_synthesizes_a_private_constant_column,
    test_apply_is_idempotent_and_respects_clear,
    test_ops_for_absent_tables_stay_in_log_but_do_not_apply,
    test_date_column_binding_survives_to_record,
    test_multiple_measures_get_distinct_private_columns,
    test_unsupported_currency_and_non_monetary_measure_are_rejected,
    test_direct_request_and_missing_basis_are_rejected,
    test_legacy_persisted_set_requires_restatement,
    test_clear_allows_replacement_sheet_while_active_claim_is_rechecked,
    test_world_rate_binding_uses_claimed_measure_and_date,
    test_unclaimed_measure_cannot_inherit_another_measures_currency,
    test_orchestrator_attests_only_current_user_quotes,
    test_orchestrator_binds_only_unambiguous_column_as_table_errors,
]


def main():
    failures = []
    for test in TESTS:
        try:
            test()
            print(f"  ok   {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failures.append(test.__name__)
            print(f"  FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\ndataset semantics: {len(TESTS) - len(failures)} passed, {len(failures)} failed")
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    sys.exit(main())
