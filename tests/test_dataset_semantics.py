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
    assert effective(log, _tables()) == {}
    log.extend(_validated(_set("CHF")))
    assert effective(log, _tables())[("responses", "budget")]["currency"] == "CHF"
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
        validate_ops([_set(column="country")], [{"name": "responses",
                     "columns": ["country"], "rows": [["France"]]}], attested=True)
        raise AssertionError("a column of words must be rejected")
    except DatasetOpError:
        pass


def test_what_a_person_says_of_a_column_of_numbers_holds_whatever_its_header():
    """"These are in dollars" was refused of a column headed "Salary", "Rent" or "Gehalt": which columns hold money went by
    21 English header words. The person's statement says it. A sheet that gives each line's currency already keeps it: a
    column of codes is found by its cells, whatever it is headed, and one the conversation added before is no other."""
    for header in ("Salary", "Rent", "Gehalt", "Employees"):
        tables = [{"name": "responses", "columns": ["Name", header], "rows": [["Ann", 100], ["Bob", 80]]}]
        records = apply(tables, _validated(_set("USD", column=header), tables=tables))
        assert [(record["column"], record["currency"]) for record in records] == [(header, "USD")], records
        assert tables[0]["grid"]["units"] == {header: "USD"} and [row[-1] for row in tables[0]["rows"]] == ["USD", "USD"], tables[0]
    for codes in ("Currency", "Devise", "Cur."):
        tables = [{"name": "responses", "columns": ["Name", "Salary", codes], "rows": [["Ann", 100, "EUR"], ["Bob", 80, "GBP"]]}]
        try:
            _validated(_set(column="Salary"), tables=tables)
            raise AssertionError(f"a sheet whose {codes!r} column gives each line's currency needs no statement of one")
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


def test_a_claim_the_sheet_no_longer_bears_out_says_nothing():
    """The review of 2026-12-25: "amounts are in euros" was stored, the sheet gained a currency column (as the refusal
    itself told the person to do), and every later question on it was refused, whatever it asked. The sheet outranks
    the claim, so the claim is left out; so is one whose amounts are no longer all numbers, whose dates no longer read,
    or that was stored without its authenticated provenance. It holds again once the sheet bears it out."""
    claim = _validated(_set(date_column="submitted"))
    gained = _tables()
    gained[0]["columns"].append("currency")
    gained[0]["rows"] = [row + ["USD"] for row in gained[0]["rows"]]
    noted, undated = _tables(), _tables()
    noted[0]["rows"][0][3] = "to be agreed"
    undated[0]["rows"][0][0] = "last week"
    for tables in (gained, noted, undated):
        before = [list(tables[0]["columns"]), [list(row) for row in tables[0]["rows"]]]
        assert apply(tables, claim) == [] and [tables[0]["columns"], tables[0]["rows"]] == before, tables
    assert apply(_tables(), [_set()]) == [], "a claim stored without its provenance"
    assert [row["currency"] for row in apply(_tables(), claim)] == ["EUR"]
    # A claim the sheet does not bear out keeps no other from it.
    rows = _tables()
    rows[0]["columns"].append("cost")
    rows[0]["rows"] = [row + ["a lot"] for row in rows[0]["rows"]]
    both = claim + [{**claim[0], "column": "cost", "metadata": {"currency": "GBP"}}]
    assert [(row["column"], row["currency"]) for row in apply(rows, both)] == [("budget", "EUR")]


def test_a_stated_currency_stays_on_the_tab_it_was_said_of():
    """The review of 2026-12-25: a tab's identifier is given among the request's tabs, and a stated currency was kept by
    it. "Sales - US" alone is "sales_us"; with "Sales (US)" added, that tab is, and the euros moved to it. The same for
    tabs named in no Latin letter. The claim keeps the tab's own name, also when the tab is cleared, moved or gone."""
    from engine.request_validation import validate_tables

    def tabs(*names):
        return [{"name": table["name"], "display_name": table["display_name"], "columns": ["item", "amount"], "rows": [["a", "1"]]}
                for table in validate_tables([{"name": name, "data": "item,amount\na,1"} for name in names])]

    def marked(names, log):
        tables = tabs(*names)
        apply(tables, log)
        return [table["display_name"] for table in tables if len(table["columns"]) == 3]

    for tab, added in (("Sales - US", "Sales (US)"), ("売上", "予算"), ("Sales", "Costs")):
        alone = tabs(tab)
        log = _validated(_set(table=alone[0]["name"], column="amount"), tables=alone)
        assert log[0]["sheet"] == tab
        for names in ((tab,), (tab, added), (added, tab)):
            assert marked(names, log) == [tab], (names, marked(names, log))
        assert marked((added,), log) == [], "its tab is not here"
        beside = tabs(tab, added)
        clear = {"op": "clear_measure_metadata", "table": beside[0]["name"], "column": "amount",
                 "basis": {"source": "conversation", "text": "not euros"}}
        assert marked((tab, added), log + _validated(clear, tables=beside)) == []
    # One stored before its tab's name was kept with it is found by its identifier, as it was.
    stored = {key: value for key, value in _validated(_set())[0].items() if key != "sheet"}
    assert [row["table"] for row in apply(_tables(), [stored])] == ["responses"]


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
    # ("there is no sheet named 'Budget' here"). A case-only difference is the same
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


TESTS = [
    test_a_stated_currency_is_the_sheets_unit_not_a_column_it_reads,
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
    test_what_a_person_says_of_a_column_of_numbers_holds_whatever_its_header,
    test_direct_request_and_missing_basis_are_rejected,
    test_a_claim_the_sheet_no_longer_bears_out_says_nothing,
    test_a_stated_currency_stays_on_the_tab_it_was_said_of,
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
