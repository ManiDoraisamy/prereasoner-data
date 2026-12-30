"""Hermetic adversarial tests for the registered typed-calculation engine."""
from __future__ import annotations

import sys
from decimal import Decimal

from engine.currency_intent import (
    CurrencyIntentKind, currency_conversion_target, currency_intent, currency_rate_target,
)
from engine.knowledge import KnowledgeReasoner
from engine.numeric import coerce_numeric, parse_decimal, wire_decimal
from engine.pg import _numeric_to_py
from engine.calculations import (
    ComputationEvidence,
    assess_calculations,
    calculation_clarify,
    describe_computation,
    unserved,
)
from engine.sql_ast import (
    Aggregate, BinaryExpr, ColumnRef, Join, Literal, SQLType,
    SelectItem, SelectQuery, SetQuery, render_query,
)
from engine.sql_schema import SchemaGraph
from engine.tables import TableQuery, table_from_rows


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


ORDERS = {
    "name": "orders",
    "columns": ["currency", "amount"],
    "rows": [["EUR", 310], ["GBP", 100], ["USD", 95]],
}
USD_RATES = {
    "name": "fx",
    "columns": ["currency_code", "rate_to_usd"],
    "rows": [["EUR", 1.5], ["GBP", 2.0], ["USD", 1.0]],
}
EDGE = {
    "from_table": "orders", "from_col": "currency",
    "to_table": "fx", "to_col": "currency_code",
}


SUM_AMOUNT = 'SELECT SUM("orders"."amount") FROM "orders"'
AVG_AMOUNT = 'SELECT AVG("orders"."amount") FROM "orders"'


def test_intent_is_not_a_bare_currency_phrase():
    count = currency_intent("how many orders in USD")
    output = currency_intent("total order amount in euros")
    european_output = currency_intent("total amount in Europe in British pounds")
    explicit = currency_intent("convert USD to EUR")
    ok(count is not None and count.kind == CurrencyIntentKind.FILTER,
       "COUNT + in USD is a row filter")
    ok(output is not None and output.kind == CurrencyIntentKind.OUTPUT,
       "aggregate + in euros is an output-unit request")
    ok(european_output is not None and european_output.kind == CurrencyIntentKind.OUTPUT
       and european_output.target == "GBP",
       "geographic Europe plus GBP on a total keeps GBP as output units, not a row filter")
    ok(explicit is not None and explicit.kind == CurrencyIntentKind.OUTPUT and explicit.explicit,
       "explicit convert-to phrase is an output conversion")
    ok(currency_conversion_target("how many orders in USD") is None,
       "filter intent cannot activate FX enrichment or conversion ranking")
    ok(currency_conversion_target("total order amount in JPY") == "JPY",
       "pinned ISO/CLDR codes are recognized beyond three hand-written aliases")
    ok(currency_intent("show orders in top category") is None,
       "ordinary lowercase words that collide with ISO codes do not become currency intent")
    ok(currency_rate_target("rate_to_abc") is None,
       "malformed rate columns cannot enter typed FX availability")

    # Contrastive intent matrix: geography does not turn an output unit into a source-currency
    # filter, while COUNT and explicit negation remain row-selection requests.
    matrix = (
        ("how many orders are in GBP", CurrencyIntentKind.FILTER, "GBP"),
        ("total amount in Europe in GBP", CurrencyIntentKind.OUTPUT, "GBP"),
        ("total amount in Europe in British pounds", CurrencyIntentKind.OUTPUT, "GBP"),
        ("convert total amount from EUR to GBP", CurrencyIntentKind.OUTPUT, "GBP"),
        ("orders not in USD", CurrencyIntentKind.FILTER, "USD"),
    )
    for phrase, expected_kind, expected_target in matrix:
        intent = currency_intent(phrase)
        ok(intent is not None and intent.kind == expected_kind and intent.target == expected_target,
           f"currency intent keeps scope and output/filter semantics: {phrase!r}")


def test_missing_typed_evidence_fails_closed():
    eur_orders = {**ORDERS, "rows": [["EUR", 10], ["EUR", 20]]}
    reasoner = object.__new__(KnowledgeReasoner)
    response = reasoner._verify_calculations(
        {"question": "total order amount in euros", "sql": "SELECT 30",
         "result": {"columns": ["total"], "rows": [[30]]}},
        (eur_orders,), "total order amount in euros", (),
    )
    ok(response["clarify"] is True and response["result"] is None
       and response["currency"]["computation"]["verified"] is False,
       "a route without typed computation evidence cannot release a numeric answer")


def test_a_calculation_at_the_wrong_grain_is_not_satisfied():
    # Regression: the verifier checked the ratio EXPRESSION but never the requested GRAIN, so
    # "gdp per capita by country" was certified satisfied while the query computed one global
    # SUM(gdp)/SUM(population) = 43.54 instead of France 43.28 / Germany 49.40 / Italy 35.59.
    # A figure at the wrong grain is a different quantity, not a coarser version of the right one.
    countries = {"name": "countries", "columns": ["country", "gdp", "population"],
                 "rows": [["France", 2900.0, 67.0], ["Germany", 4100.0, 83.0],
                          ["Italy", 2100.0, 59.0]]}
    graph = SchemaGraph.from_tables((countries,), ())

    def column(name):
        return graph.column_map[("countries", name)].ref

    ratio = BinaryExpr(Aggregate("SUM", column("gdp")), "/", Aggregate("SUM", column("population")))
    ungrouped = SelectQuery((SelectItem(ratio, alias="per_capita"),), "countries")
    grouped = SelectQuery(
        (SelectItem(column("country")), SelectItem(ratio, alias="per_capita")),
        "countries",
        group_by=(column("country"),),
    )

    question = "gdp per capita by country"
    rows = assess_calculations(question, (countries,), graph, describe_computation(ungrouped))
    ok(bool(rows) and rows[0]["status"] != "satisfied",
       "a ratio computed over every row does not answer a per-country question")
    ok(bool(rows) and "countries.country" in (rows[0].get("reason") or ""),
       "the decline names the grain the question asked for")

    # the SAME calculation at the requested grain is satisfied — this must not simply ban ratios
    grouped_rows = assess_calculations(question, (countries,), graph, describe_computation(grouped))
    ok(bool(grouped_rows) and grouped_rows[0]["status"] == "satisfied",
       "the same ratio grouped by country is satisfied")

    # Every set-operation branch must preserve the requested grain. Merely projecting `country`
    # beside an aggregate is not grouping and cannot let an ungrouped branch borrow evidence from
    # the correctly grouped branch.
    projected_ungrouped = SelectQuery(
        (SelectItem(column("country")), SelectItem(ratio, alias="per_capita")),
        "countries",
    )
    mixed_grain = SetQuery(grouped, "UNION", projected_ungrouped)
    mixed_rows = assess_calculations(
        question, (countries,), graph, describe_computation(mixed_grain),
    )
    ok(bool(mixed_rows) and mixed_rows[0]["status"] != "satisfied",
       "one grouped set branch cannot certify an ungrouped branch")

    # a question requesting NO grain is unaffected, so the check cannot swallow plain aggregates
    plain = assess_calculations("gdp per capita", (countries,), graph,
                                describe_computation(ungrouped))
    ok(bool(plain) and plain[0]["status"] == "satisfied",
       "an ungrouped question is still answered by an ungrouped ratio")


def test_grain_check_accepts_either_side_of_an_equality_join():
    # "by country" binds to BOTH sales.country and tax_rates.country; grouping by either yields the
    # same grain, so requiring literal identity would report every joined calculation as ungrouped.
    sales = {"name": "sales", "columns": ["country", "amount"],
             "rows": [["France", 100.0], ["Germany", 200.0]]}
    rates = {"name": "tax_rates", "columns": ["country", "tax_fraction"],
             "rows": [["France", 0.2], ["Germany", 0.19]]}
    edge = {"from_table": "sales", "from_cols": ["country"],
            "to_table": "tax_rates", "to_cols": ["country"]}
    graph = SchemaGraph.from_tables((sales, rates), (edge,))

    def column(table, name):
        return graph.column_map[(table, name)].ref

    grouped = SelectQuery(
        (SelectItem(column("sales", "country")),
         SelectItem(Aggregate("SUM", BinaryExpr(column("sales", "amount"), "*",
                                                column("tax_rates", "tax_fraction"))),
                    alias="tax_amount")),
        "sales",
        joins=(Join("tax_rates", column("sales", "country"), column("tax_rates", "country")),),
        group_by=(column("sales", "country"),),
    )
    rows = assess_calculations("total tax on sales by country", (sales, rates), graph,
                               describe_computation(grouped))
    ok(bool(rows) and rows[0]["status"] == "satisfied",
       "grouping by one side of an equality join realizes the requested grain")


def test_verifier_rejects_arithmetic_over_an_incomplete_join():
    sales = {"name": "sales", "columns": ["country", "effective_date", "amount"],
             "rows": [["FR", "2024-01-01", 100]]}
    rates = {"name": "tax_rates", "columns": ["country", "effective_date", "tax_percent"],
             "rows": [["FR", "2024-01-01", 20]]}
    edge = {"from_table": "sales", "from_cols": ["country", "effective_date"],
            "to_table": "tax_rates", "to_cols": ["country", "effective_date"]}
    graph = SchemaGraph.from_tables((sales, rates), (edge,))
    def column(table, name):
        return graph.column_map[(table, name)].ref
    expression = Aggregate("SUM", BinaryExpr(
        column("sales", "amount"),
        "*",
        BinaryExpr(column("tax_rates", "tax_percent"), "/", Literal(100.0, SQLType.REAL)),
    ))
    incomplete = SelectQuery(
        (SelectItem(expression, alias="tax_amount"),),
        "sales",
        joins=(Join(
            "tax_rates",
            column("sales", "country"),
            column("tax_rates", "country"),
        ),),
    )
    assessment = assess_calculations(
        "total tax amount", (sales, rates), graph, describe_computation(incomplete),
    )[0]
    ok(assessment["status"] == "unmet",
       "matching arithmetic cannot certify a rate joined on only part of its composite key")


def test_unverified_non_currency_calculation_fails_closed():
    economy = {"name": "economy", "columns": ["gdp", "population"], "rows": [[3000, 60]]}
    graph = SchemaGraph.from_tables((economy,), ())
    assessment = assess_calculations(
        "GDP per capita", (economy,), graph, ComputationEvidence.unverified(),
    )[0]
    ok(assessment["status"] == "unmet" and assessment["computation"]["verified"] is False,
       "the shared fail-closed contract applies to non-currency calculations")


def _served(response, tables, question):
    """KnowledgeQuery.serve over the own-data path's ``response`` (engine/tables.py TableQuery.serve stood in)."""
    from unittest.mock import patch

    from engine.knowledge_query import KnowledgeQuery
    owner = object.__new__(KnowledgeQuery)
    with patch.object(owner, "ingest", return_value=(tables, [])), \
            patch.object(owner, "schema", return_value=([], {}, {})), \
            patch.object(KnowledgeQuery, "_measure_refusal", return_value=None), \
            patch.object(TableQuery, "serve", return_value=dict(response)):
        return owner.serve(tables, question)


def test_a_clarification_about_the_data_is_not_replaced_by_the_calculation_gate():
    """"total budget in Africa", asked in US dollars, matched no rows. The calculation gate replaced that
    clarification with "the selected planner supplied no typed calculation evidence", and the renderer showed it as
    the whole reply (Chrome gate, 2026-10-04). A clarification has no number to certify: the retry's word that the
    sheet cannot answer the question and a decomposition request stand under a currency question."""
    question = "total order amount in euros"
    reasoner = KnowledgeReasoner.__new__(KnowledgeReasoner)
    cannot = {"question": question, "clarify": True, "result": None,
              "reason": "This sheet has no amount in euros to total."}
    ok(reasoner._verify_calculations(cannot, (ORDERS, USD_RATES), question, (EDGE,)) is cannot,
       "the retry's word that the sheet cannot answer stands under a currency question")
    decomposition = {"question": question, "clarify": True,
                     "decomposition_required": {"reason": "compound analysis"},
                     "model": "engine - typed AST decomposition requested"}
    ok(reasoner._verify_calculations(decomposition, (ORDERS, USD_RATES), question, (EDGE,)) is decomposition,
       "a decomposition request reaches the orchestrator under a currency question")


def test_an_empty_total_says_which_calculation_could_not_be_made():
    """The Community launch test (2026-10-08): with no exchange rate for the day, converting the France orders to
    US dollars dropped every row, and the reply was "No rows in your data match this question" though the rows
    matched. The unmet conversion is the reason the total is empty, so it is the reply (KnowledgeQuery.serve,
    calculation_clarify). Contrast: an empty total with every calculation made is served as the answer it is, whose
    reply says that nothing is so or that it is not recorded (engine/answer_presentation.py terminal_reply)."""
    question = "total amount in France in US dollars"
    computation = {"verified": True, "branches": [{"outputs": [{"numeric": True, "aggregate_functions": ["SUM"]}]}]}
    gap = {"specification": "currency", "target": "USD", "status": "unmet", "realization": None,
           "reason": "5 of 5 rows have no ECB reference rate for their (currency, date) - outside published coverage",
           "proposal": ""}
    unconverted = _served({
        "sql": 'SELECT SUM("orders"."amount" * "exchange_rate"."rate") FROM "orders"',
        "result": {"columns": ["total_usd"], "rows": [[None]]}, "computation": computation,
        "calculations": [gap]}, [ORDERS], question)
    ok(unconverted["clarify"] and "No rows in your data match" not in unconverted["reason"]
       and unconverted["unmet"][0]["reason"] == gap["reason"],
       "an empty total names the conversion it could not make")
    matched_none = _served({
        "sql": 'SELECT SUM("orders"."amount") FROM "orders"',
        "result": {"columns": ["total_usd"], "rows": [[None]]}, "computation": computation,
        "calculations": [{**gap, "status": "satisfied"}]}, [ORDERS], question)
    ok(not matched_none.get("clarify") and matched_none["result"]["rows"] == [[None]],
       "an empty total with its calculations made is served as the answer it is")


def test_a_calculation_clarification_is_a_sentence_for_the_user():
    """The reply is the clarification's reason (engine/answer_presentation.py). The check's own
    reason stays in `unmet`, for traces and the chat model."""
    technical = "the selected planner supplied no typed calculation evidence"
    usd = {"specification": "currency", "target": "USD", "status": "unmet", "reason": technical}
    cases = {
        "I couldn't confirm this amount in USD.": usd,
        "Your data doesn't say which currency the amounts are in, so I can't convert them into USD. "
        "Which currency are they in?": {**usd, "source_currency": {"state": "absent", "values": []}},
        "Your data gives these amounts in EUR, and I couldn't convert them into USD.":
            {**usd, "source_currency": {"state": "observed", "values": ["EUR"]}},
        "Your data gives these amounts in CHF, EUR and GBP, and I couldn't convert them into USD.":
            {**usd, "source_currency": {"state": "observed", "values": ["CHF", "EUR", "GBP"]}},
        "Your data gives these amounts in several currencies, and I couldn't convert them into USD.":
            {**usd, "source_currency": {"state": "several", "values": []}},
        "Your data gives these amounts in another currency, and I couldn't convert them into USD.":
            {**usd, "source_currency": {"state": "other", "values": []}},
        "I couldn't calculate this for each country.":
            {**usd, "unrealized_grouping": [{"table": "orders", "column": "country"}]},
        "I couldn't tell whether to add or subtract the commission.": {
            "specification": "rate_application", "target": "commission", "status": "unmet", "reason": technical,
            "attributes": {"unsupported": "the requested add-or-subtract direction is ambiguous"}},
        "I couldn't confirm how to apply the tax rate.": {
            "specification": "rate_application", "target": "tax", "status": "unmet", "reason": technical},
        "I couldn't confirm the ratio this question asks for.": {
            "specification": "ratio", "target": "ratio", "status": "unmet", "reason": technical},
    }
    for sentence, assessment in cases.items():
        response = calculation_clarify("q", {"sql": "SELECT 1"}, (assessment,))
        ok(response["reason"] == sentence, f"plain clarification: {response['reason']!r}")
        ok(response["unmet"][0]["reason"] == technical, "the check's own reason stays in unmet")


def test_decimal_execution_is_exact_and_backend_compatible():
    table = table_from_rows(
        "ledger", ["amount", "rate"],
        [["9007199254740993.1", "0.1"], ["0.1", "0.2"]],
    )
    schema = [
        {"table": "ledger", "name": "amount", "affinity": "REAL"},
        {"table": "ledger", "name": "rate", "affinity": "REAL"},
    ]
    amount = ColumnRef("ledger", "amount", SQLType.REAL)
    rate = ColumnRef("ledger", "rate", SQLType.REAL)
    query = SelectQuery((
        SelectItem(Aggregate("SUM", amount), alias="amount_total"),
        SelectItem(Aggregate("SUM", BinaryExpr(amount, "*", rate)), alias="converted_total"),
    ), "ledger")
    columns, rows = TableQuery().execute(
        {"ledger": table}, schema, render_query(query), query=query,
    )
    ok(columns == ["amount_total", "converted_total"], "decimal execution preserves aliases")
    ok(rows == [("9007199254740993.2", "900719925474099.33")],
       "SQLite decimal dialect preserves sums and row-level multiplication exactly")
    ok(_numeric_to_py("9007199254740993.2", None) == rows[0][0],
       "PostgreSQL and SQLite normalize an inexact-for-float decimal identically")
    ok(_numeric_to_py("2.5", None) == 2.5 and _numeric_to_py("300.000", None) == 300,
       "exactly representable fractions and integral decimals retain ergonomic JSON number types")
    ok(parse_decimal("9007199254740993.1") == Decimal("9007199254740993.1")
       and wire_decimal(Decimal("0.1")) == "0.1",
       "parsing and wire normalization never round through float")
    divided = SelectQuery((SelectItem(BinaryExpr(
        Literal(1, SQLType.INTEGER), "/", Literal(3, SQLType.INTEGER),
    ), alias="third"),), "ledger", limit=1)
    _columns, divided_rows = TableQuery().execute(
        {"ledger": table}, schema, render_query(divided), query=divided,
    )
    ok(divided_rows == [("0.33333333333333333333",)],
       "SQLite division keeps the exact 20-place fractional contract")
    ok("decimal_div(1, 3)" in render_query(divided, dialect="sqlite_decimal"),
       "the executed dialect never casts exact division operands to binary REAL")
    ok(coerce_numeric("2024.5", "INTEGER") is None,
       "integer ingestion rejects fractional values instead of silently truncating them")
    ok(wire_decimal(parse_decimal("1e100", enforce_input_bounds=False)) == 10 ** 100,
       "exact calculation results may exceed the bounded uploaded-operand width")
    try:
        parse_decimal("1e1001")
    except ValueError:
        pass
    else:
        raise AssertionError("unbounded decimal exponent was accepted")


def test_training_database_adapter_preserves_postgres_decimal():
    import psycopg2.extensions

    original = psycopg2.extensions.string_types[1700]
    from training.lib import pg as training_pg  # noqa: F401

    ok(psycopg2.extensions.string_types[1700] is original,
       "training database imports must not replace PostgreSQL's exact NUMERIC caster")


def _currency_record(question, **amounts):
    """The currency record of an own-data answer whose amounts are read as ``amounts`` says (core.AmountsEvidence)."""
    from engine.calculations import assess_currency
    from engine.calculations.core import AmountsEvidence
    held = {key: frozenset(value) if key in ("held", "kept", "excluded") else value for key, value in amounts.items()}
    rows = assess_currency(question, ComputationEvidence((), amounts=AmountsEvidence(**held)))
    assert len(rows) <= 1, rows
    return rows[0] if rows else None


def test_an_amount_is_kept_from_a_person_only_where_the_sheet_says_it_is_in_another_currency():
    """"What is the average salary in euros?" of a sheet that names no currency was asked back, "Your data doesn't say which
    currency the amounts are in", as every column not headed by one of 21 English words was (13 of 17 made-up questions, 31 of
    44 of a second set on the engine live on 2026-12-28), and the same total of a column headed "Amount" had its number. What
    an answer's amounts are in is what the sheet says of them: read in the currency asked for, in it as they stand, in none
    the sheet names, or in another, which alone is kept from the person, and that only where the question is sure to want the
    currency, nothing could read the amounts in it and the answer is an amount. A conversion asked for by name of a sheet that
    names no currency still asks which it is."""
    asked, sure = "what is the average salary in euros?", {"asked": "EUR", "sure": True}
    row = _currency_record(asked, **sure, held=("unsaid",), figure=True)
    ok(row["status"] == "satisfied" and row["realization"] == "unit_annotation" and not unserved(row),
       "amounts of no named currency are the number asked for")
    ok(_currency_record("wie hoch ist das Gehalt im Schnitt", **sure, held=("unsaid",), figure=True)["realization"] == "unit_annotation",
       "whether a currency is wanted is the convert question's to say, in any language")
    row = _currency_record("convert the total salary to euros", **sure, held=("unsaid",), figure=True)
    ok(unserved(row) and row["source_currency"]["state"] == "absent", "a conversion ordered by name needs a currency to convert from")
    row = _currency_record("convert the total salary to euros", asked="EUR", sure=False, held=("unsaid",), figure=True)
    ok(not unserved(row), "a question not sure to want one is not asked back for it")

    row = _currency_record(asked, **sure, converted=True, held=(), figure=True)
    ok((row["status"], row["realization"], row["target"], row["figure"]) == ("satisfied", "converted", "EUR", True), "amounts read at their rates")
    row = _currency_record(asked, **sure, converted=True, left_out="2 of 5", figure=True)
    ok(row["status"] == "partial" and not unserved(row) and row["reason"].endswith("2 of 5 had no rate and are left out"),
       "amounts no rate reached are told and the rest served")
    row = _currency_record(asked, **sure, held=("EUR",), figure=True)
    ok((row["status"], row["realization"]) == ("satisfied", "identity"), "amounts in the currency asked for are in it as they stand")

    row = _currency_record("total order amount in KWD", asked="KWD", sure=True, held=("EUR", "GBP"), figure=True)
    ok(unserved(row) and row["source_currency"] == {"state": "observed", "values": ["EUR", "GBP"]},
       "euros and pounds no rate reads in dinars are never served as dinars")
    for held, state in ((("own",), "several"), (("other",), "other"), (("USD", "unsaid"), "observed")):
        row = _currency_record(asked, **sure, held=held, figure=True)
        ok(unserved(row) and row["source_currency"]["state"] == state, f"amounts told in others are kept back: {held}")
    ok(_currency_record(asked, **sure, held=("USD",), names=True) is None, "one currency picks the same name in every other")
    ok(unserved(_currency_record(asked, **sure, held=("USD", "GBP"), names=True)), "two of them do not: 100 USD is no more than 90 GBP")
    ok(unserved(_currency_record(asked, **sure, held=("own",), names=True)), "nor does a column whose lines each have their own")
    ok(_currency_record(asked, asked="EUR", sure=False, held=("USD",), figure=True) is None, "a question not sure to want euros has its dollars")
    ok(_currency_record(asked, **sure, held=("USD",), offered=True, figure=True) is None, "the choice was offered the converted amounts and took these")
    ok(_currency_record("how many patients in ALL wards", asked="ALL", sure=True, held=()) is None, "an answer that reads no money names no currency")

    ok(_currency_record("how many orders in EUR", kept=("EUR",))["realization"] == "currency_filter", "lines kept by a code are a filter")
    ok(_currency_record("orders not in USD", excluded=("USD",))["realization"] == "currency_exclusion", "lines left out by one an exclusion")
    ok(_currency_record("how many orders in EUR", kept=("USD",)) is None and _currency_record("how many orders") is None, "no other lines are")


def test_a_question_that_may_name_a_currency_is_asked_which_one():
    """The convert question is asked only where a question or its sheet shows a currency (engine/currency_intent.py
    names_a_currency): by a phrase the pattern holds, a sign, or an ISO code in capitals, in any language."""
    from engine.currency_intent import names_a_currency
    for question in ("average salary in euros", "Gesamtsumme in EUR", "¿cuál es el total en USD?", "合計は€でいくら", "what is it in £?", "average dose in ALL patients"):
        ok(names_a_currency(question), f"may name one: {question!a}")
    for question in ("how many orders are there", "total salary", "show orders in top category", "Durchschnitt der Miete", "try the all items list"):
        ok(not names_a_currency(question), f"names none: {question!a}")


TESTS = [
    test_an_amount_is_kept_from_a_person_only_where_the_sheet_says_it_is_in_another_currency,
    test_a_question_that_may_name_a_currency_is_asked_which_one,
    test_intent_is_not_a_bare_currency_phrase,
    test_missing_typed_evidence_fails_closed,
    test_a_calculation_at_the_wrong_grain_is_not_satisfied,
    test_grain_check_accepts_either_side_of_an_equality_join,
    test_verifier_rejects_arithmetic_over_an_incomplete_join,
    test_unverified_non_currency_calculation_fails_closed,
    test_a_clarification_about_the_data_is_not_replaced_by_the_calculation_gate,
    test_an_empty_total_says_which_calculation_could_not_be_made,
    test_a_calculation_clarification_is_a_sentence_for_the_user,
    test_decimal_execution_is_exact_and_backend_compatible,
    test_training_database_adapter_preserves_postgres_decimal,
]


def main():
    for test in TESTS:
        try:
            test()
        except Exception as exc:  # keep the repository's aggregated P/F test convention
            ok(False, f"{test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\ntest_calculations: {P} passed, {F} failed")
    sys.exit(1 if F else 0)


if __name__ == "__main__":
    main()
