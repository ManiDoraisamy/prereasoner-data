"""The program path with the Decisions API in its two places (engine/program/answer.py, closed.py, stock.py, dates.py), on
small synthetic sheets. Hermetic: engine.llm.DECISIONS_TRANSPORT is a fake that answers each closed question by a rule
of the test's own, the stock reader's backbone is a fake whose vectors come from a text's hash (a phrase and a target of
the same text read alike), and nothing reaches a network, a model file or Postgres.

usage: python -X utf8 -m tests.test_answer"""
from __future__ import annotations

import datetime as dt
import hashlib
import time
import json
import math
import re
import sys
from dataclasses import replace

import numpy as np

import engine.llm as llm
import engine.program.stock as stock
from engine.program.answer import ANSWERED, ERRED, LATE, WARNED, answer, prepare
from engine.program.catalog import Catalog
from engine.program.closed import (CHOICE_NONE, CHOOSE_K, P_FLOOR, holds_record, holds_scores, NONE, SAID_OPTIONS_MOST, TAB_IN_VIEW_CONVENTION, W, answer_key, choice_record, choose_answer, fused_reading, preview,
                                   ReadingRecord, composed_period_scores, reading_record, said_record, said_scores, said_spans, sheet_state, stated_period_question,
                                   value_set_question, written_day_questions)
from engine.program.dates import typed_dates
from engine.program.index import index_of
from engine.program.decoder import Decoder
from engine.program.language import Agg, Check, Col, Equals
from engine.program.names import ANY, COUNT, PERCENT_OP, SAID_ABOVE, SLOT_CONTAINS, SLOT_NUMBER, SLOT_PERIOD, SLOT_ROW_OP, SLOT_SAID, SLOT_SIZED, SLOT_VALUE, STARTS, SUM, coordinate
from engine.program.store import RequestTables
from engine.sheet import compile_workbook, workbook_from_json

ROWS = [["Region", "Product", "Amount", "Date", "Year built"],
        ["East", "Pens", 120.0, "2024-01-05", 1990.0],
        ["West", "Pens", 80.0, "2024-02-11", 1985.0],
        ["East", "Ink", 45.5, "2023-03-02", 2001.0],
        ["North", "Paper", 60.0, "2024-03-19", 1979.0],
        ["West", "Ink", 30.0, "2023-07-23", 2010.0],
        ["East", "Paper", 75.0, "2024-08-30", 1995.0],
        ["North", "Pens", 20.0, "2023-11-14", 2005.0]]


def _workbook(rows=ROWS, name="Orders", more=()):
    tabs = [{"name": name, "rows": rows}, *more]
    return workbook_from_json({"name": "book", "tabs": tabs})


def _as_it_lies(prepared):
    """A preparation without its tables laid out other ways: the tests of one reading's calls and lists read the
    sheet's own layout alone."""
    return replace(prepared, arranged={})


def _catalog(rows=ROWS, **more):
    return Catalog.from_model(compile_workbook(_workbook(rows, **more)))


class FakeBackbone:
    """A local vector source as engine/program/stock.py reads one: vectors from a text's hash, the same text reading the
    same and different texts nearly orthogonal, on the model worker (``local``). A test that counts or holds what is
    encoded overrides ``encode_texts``."""
    dim = 32
    local = True
    name = "fake"

    def encode_texts(self, texts, *, max_tokens=32, batch=32):
        distinct = sorted(set(texts), key=lambda text: (len(text), text))
        vectors = [[(hashlib.sha256(f"{text}|{i}".encode()).digest()[0] - 127.5) / 127.5 for i in range(self.dim)] for text in distinct]
        return distinct, np.asarray(vectors, dtype=np.float32).reshape(len(distinct), self.dim)

    def encode(self, texts):
        distinct, vectors = self.encode_texts(list(texts))
        vectors = vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9)
        row = {text: at for at, text in enumerate(distinct)}
        return vectors[[row[text] for text in texts]].reshape(len(texts), self.dim)

    def text_tokens(self, texts, *, max_tokens=32):
        return [min(len(text) + 2, max_tokens) for text in texts]

    def scaled(self, similarity):
        return similarity

    def warm(self):
        """Nothing to load."""


# The hermetic suites' mark: the fitted formula's form read on the choice's mass alone, under the cuts the mark was
# served at until 2026-12-12 (very likely wrong below 0.42, likely wrong below 0.575, very likely correct from 0.95).
# A fake API's reading has no spread of a real one, so these suites test how the cuts split a mark into its four levels;
# tests/test_mark.py reads the fitted formula itself (engine/data/mark.json).
T_ERR, T_FLAG, T_SURE = 0.42, 0.575, 0.95


def _marks_on_mass():
    from engine.program import mark
    mark._FORMULA = mark.MarkFormula(tuple(1.0 if name == "mass" else 0.0 for name in mark.FEATURES), 0.0, T_ERR, T_FLAG, T_SURE)


def _use_fake_reader():
    stock._READER = stock.StockReader(FakeBackbone())
    _marks_on_mass()


class FakeTransport:
    """Answers a body as the endpoint does: each question's probabilities over exactly its options. rule(name, question,
    state) -> {option: weight} for the options it favours; the rest share what is left. A test's sheet holds what its
    question asks (the holding call) unless the rule says otherwise."""

    def __init__(self, rule):
        self.rule, self.bodies = rule, []

    def __call__(self, payload: bytes) -> dict:
        body = json.loads(payload.decode("utf-8"))
        self.bodies.append(body)
        state = json.loads(body["input"][len("STATE:\n"):])
        answers = {}
        for name, question in body["questions"].items():
            favoured = self.rule(name, question, state) or ({"held": 1.0} if name.startswith("held_") else {})
            rest = [option for option in question["criteria"] if option not in favoured]
            left = max(0.0, 1.0 - sum(favoured.values()))
            answers[name] = {"probabilities": {**favoured, **{option: left / len(rest) for option in rest}} if rest else dict(favoured)}
        return {"answers": answers, "tokens": 7}


def _no_retry_call(_payload):
    """A hermetic test's retry model (engine/llm.py QUERY_TRANSPORT): none, so a retry fails as an outage would, and no
    test reaches the network; a test of the retry sets its own (tests/test_sql_ast.py _neon)."""
    raise llm.LLMUnavailable("no retry model in a hermetic test")


def _with_transport(transport, call):
    """``call`` with the Decisions transport replaced by ``transport`` and no retry model."""
    held, held_query = llm.DECISIONS_TRANSPORT, llm.QUERY_TRANSPORT
    llm.DECISIONS_TRANSPORT = transport
    if llm.QUERY_TRANSPORT is llm._post_query:
        llm.QUERY_TRANSPORT = _no_retry_call
    try:
        return call()
    finally:
        llm.DECISIONS_TRANSPORT, llm.QUERY_TRANSPORT = held, held_query


def _option(question, needle):
    """The option whose description holds needle."""
    return next((option for option, text in question["criteria"].items() if needle in text), None)


def _reading_rule(name, question, state):
    """The reading a person would give "total amount for East in 2024": a sum of Amount, filtered by Region = East."""
    wanted = {"form": "agg", "aggregate": "sum", "measure": "Amount", "value": "'East'", "filter": "Region", "answer_type": "number"}
    if name in wanted and _option(question, wanted[name]) is not None:
        return {_option(question, wanted[name]): 0.8, NONE: 0.15} if NONE in question["criteria"] else {_option(question, wanted[name]): 0.9}
    if NONE in question["criteria"]:
        return {NONE: 0.9}
    return {}


def _stock_reading(question, catalog):
    _use_fake_reader()
    decoder = Decoder(catalog)
    decoder.warm()
    return stock.stock_reader().read(question, catalog, decoder, stock.workbook_targets(catalog))


# ------------------------------------------------------------------------------------------- the per-answer decision
def test_a_candidates_probability_is_summed_over_the_same_answer() -> None:
    """Two readings returning one answer (0.3 + 0.3) beat a single likelier reading (0.35) of another."""
    _marks_on_mass()
    choice = choose_answer({"r00": 0.35, "r01": 0.3, "r02": 0.3, NONE: 0.05}, ["a", "b", "b"])
    assert choice.pick == 1 and choice.runner_up == 0 and abs(choice.mass - 0.6) < 1e-12 and choice.kind == ANSWERED


def test_the_answer_is_served_by_the_reading_the_choice_preferred() -> None:
    """Of the listings returning the likeliest answer, the one the choice gave the most probability is served ("total
    amount in France" was served as 'the size of the total of amount ... (all country → currency together)', its
    answer's first listing, where the choice preferred another reading of the same rows); the decision and the
    runner-up are the answer's, as before."""
    _marks_on_mass()
    choice = choose_answer({"r00": 0.1, "r01": 0.2, "r02": 0.5, NONE: 0.05}, ["a", "b", "a"])
    assert choice.pick == 2 and choice.runner_up == 1 and abs(choice.mass - 0.6) < 1e-12 and choice.kind == ANSWERED
    # contrastive: the first listing is served where it is the choice's likeliest of its answer
    assert choose_answer({"r00": 0.5, "r01": 0.2, "r02": 0.1}, ["a", "b", "a"]).pick == 0


def test_an_answer_worded_like_another_is_warned_never_asked_back() -> None:
    """tests.test_scale: "total Amount" on a sheet with two columns headed Amount was answered 40 at 0.87, unwarned: both
    columns' totals read "the total of Amount on orders", so the question could not tell which was computed. It was
    asked back (65658636) until the owner's order of 2026-11-21, "never ask back unless the question is wrong": an
    answer one of whose readings reads word for word like an offered reading of another answer is served warned, its
    ``alike`` the other answer's listing (the reason names it). Asked back, it moved four dev answers, two of them right
    (nt-11106, FD-0172)."""
    _marks_on_mass()
    lines = ['the total of Amount on "orders"', 'the total of Amount on "orders"', 'the number of lines on "orders"']
    alike = choose_answer({"r00": 0.87, "r01": 0.1, "r02": 0.01}, ["a", "b", "c"], lines)
    assert alike.kind == WARNED and alike.pick == 0 and alike.alike == 1 and alike.runner_up == 1
    # contrastive: the same words for the same answer, and different words for different answers, are answered
    assert choose_answer({"r00": 0.87, "r01": 0.1}, ["a", "a"], lines[:2]).kind == ANSWERED
    assert choose_answer({"r00": 0.87, "r01": 0.1}, ["a", "b"], ['the total of Amount on "orders"', 'the total of Units on "orders"']).kind == ANSWERED
    # negative: a reading past the choice's offer (CHOOSE_K) is no clash
    far = ["x"] + ["y"] * (CHOOSE_K - 1) + ["x"]
    assert choose_answer({"r00": 0.9}, ["a"] + ["b"] * CHOOSE_K, far).kind == ANSWERED


def test_a_reading_that_leaves_out_stated_summaries_carries_the_group_questions_probability() -> None:
    """The Accuracy review, 2026-12-16, on A9: a near-even group decision moved "Statewide" out of a total with nothing
    shown and no effect on the mark. A candidate's probability is the choice's times the probability of the sheet's
    reading it rests on (index.stated_probability, choose_answer's rests_on): the total without the summary lines
    rests on "Statewide" being one (0.55), its twin with them on nothing. A sure reading of the sheet (1.0) changes
    nothing; a near-even one lowers the answer's mass and may serve the twin."""
    _marks_on_mass()
    probabilities = {"r00": 0.6, "r01": 0.35, NONE: 0.05}     # r00 the total without Statewide, r01 with it
    sure = choose_answer(probabilities, ["a", "b"], (), None, (1.0, 1.0))
    assert sure == choose_answer(probabilities, ["a", "b"]) and sure.pick == 0 and abs(sure.mass - 0.6) < 1e-12
    near_even = choose_answer(probabilities, ["a", "b"], (), None, (0.55, 1.0))
    assert near_even.pick == 1 and abs(near_even.mass - 0.35) < 1e-12 and near_even.runner_up == 0, near_even
    firm = choose_answer(probabilities, ["a", "b"], (), None, (0.9, 1.0))
    assert firm.pick == 0 and abs(firm.mass - 0.54) < 1e-12 and firm.mark < sure.mark, (firm.mass, firm.mark, sure.mark)


def test_ties_go_to_the_earlier_listing() -> None:
    _marks_on_mass()
    choice = choose_answer({"r00": 0.25, "r01": 0.25, "r02": 0.25, "r03": 0.25}, ["a", "b", "a", "b"])
    assert choice.pick == 0 and choice.runner_up == 1


def test_the_marks_cuts_err_warn_and_answer() -> None:
    """The mark's cuts split it into the four levels: very likely wrong below ``erred`` (served, owed its retry, never
    asked back), likely wrong below ``flag``, answered from it. (A mass read through its log odds comes back within a
    float's error, so each cut is tested a hair above it.)"""
    _marks_on_mass()
    erred = choose_answer({"r00": T_ERR - 0.01, "r01": 0.2, NONE: 0.1}, ["a", "b"])
    assert erred.kind == ERRED and erred.pick == 0, "very likely wrong, still served (retried by the client), never asked"
    assert choose_answer({"r00": T_ERR + 1e-9, "r01": 0.2, NONE: 0.1}, ["a", "b"]).kind == WARNED
    assert choose_answer({"r00": T_FLAG - 1e-9, NONE: 0.1}, ["a"]).kind == WARNED
    assert choose_answer({"r00": T_FLAG + 1e-9, NONE: 0.1}, ["a"]).kind == ANSWERED


def test_the_mark_not_the_choices_none_decides_an_answer_is_very_likely_wrong() -> None:
    """Until 2026-12-12 an answer was very likely wrong wherever the choice held none likelier than it, whatever its
    probability; the fitted formula reads none's probability among its features (engine/program/mark.py choice_none),
    and the mark alone decides. none is still reported."""
    _marks_on_mass()
    choice = choose_answer({"r00": 0.45, NONE: 0.55}, ["a"])
    assert choice.kind == WARNED and choice.pick == 0 and choice.none == 0.55 and abs(choice.mark - 0.45) < 1e-9
    assert choose_answer({"r00": 0.40, NONE: 0.60}, ["a"]).kind == ERRED


def test_nothing_listed_errs() -> None:
    _marks_on_mass()
    assert choose_answer(None, []).kind == ERRED and choose_answer(None, []).pick is None
    assert choose_answer({NONE: 1.0}, []).kind == ERRED


def test_the_top_group_and_its_figure_are_two_answers() -> None:
    """The review of 2026-12-25 (class 1d): "how many songs were released in the year with the most releases" lists the
    top year (2020) and the top year's figure (3). Both run to the rows (2020, 3), and the answer turns the figure's
    row round afterwards (execute.answered), so keyed by the rows as run the two were one answer: the choice's 0.50 for
    the year and 0.45 for the count added to 0.95, served answered, a near coin flip as decided. A candidate is keyed
    by the rows its answer gives: the two are two answers and 0.50 against 0.45 is warned; contrast, a figure alone at
    0.95 is answered, and two readings of one answer still add."""
    songs = [["Song", "Year", "Plays"], ["a", 2019.0, 10.0], ["b", 2020.0, 20.0], ["c", 2020.0, 5.0], ["d", 2020.0, 7.0],
             ["e", 2021.0, 9.0], ["f", 2021.0, 1.0], ["g", 2018.0, 3.0]]
    group, figure = 'the Year with the most lines on "Songs"', 'the number of lines of the Year with the most lines on "Songs"'
    reads = {"form": "rank", "aggregate": "count", "answer_type": "count", "key": "Year", "direction": "highest", "entity": "group"}

    def run(split):
        def rule(name, question, state, inner=_counting_rule(reads)):
            if name != "reading":
                return inner(name, question, state)
            found = {}
            for option, text in question["criteria"].items():
                for label, line in (("group", group), ("figure", figure)):
                    if option != NONE and text.split(" -> ")[0] == line:
                        found.setdefault(label, option)
            out = {found[label]: p for label, p in split.items() if label in found}
            return {**out, NONE: round(1.0 - sum(out.values()), 6)}
        _use_fake_reader()
        prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(songs, name="Songs")))
        return _with_transport(FakeTransport(rule), lambda: answer("how many songs were released in the year with the most releases", prepared, RequestTables(prepared.catalog)))

    said = run({"group": 0.5, "figure": 0.45})
    keys = {line: key for line, key in zip(said.listed_read_as, said.listed_answers) if line in (group, figure)}
    assert len(keys) == 2 and keys[group] != keys[figure], "the top year and its count are keyed as one answer"
    assert said.kind == WARNED and abs(said.mass - 0.5) < 1e-9 and said.read_as == group, (said.kind, said.mass, said.read_as)
    alone = run({"figure": 0.95})
    assert alone.kind == ANSWERED and alone.read_as == figure and abs(alone.mass - 0.95) < 1e-9, (alone.kind, alone.mass)
    counts = {line: key for line, key in zip(said.listed_read_as, said.listed_answers)}
    assert len(set(counts.values())) < len(counts), "two readings that give one answer still share its key"


def test_answer_key_tells_rows_apart() -> None:
    assert answer_key([(1.0,)]) == answer_key(((1.0,),)) and answer_key([(1.0,)]) != answer_key([(1,)]) and answer_key([("a", 2)]) != answer_key([("a", 3)])


# ------------------------------------------------------------------------------------------------------ the records
def test_sheet_state_describes_every_column_with_three_examples() -> None:
    catalog = _catalog()
    state = sheet_state(catalog, "total amount for East")
    assert state["question"] == "total amount for East" and list(state) == ["question", "workbook"]
    table = state["workbook"][0]
    assert list(table) == ["table", "tab", "lines", "columns"] and table["tab"] == "Orders" and table["lines"] == 7
    region = table["columns"][0]
    assert region["id"] == f"{table['table']}.0" and region["header"] == "Region" and region["examples"] == ["East", "West", "North"]


def test_sheet_state_names_a_family_table_by_all_its_tabs() -> None:
    other = {"name": "Second", "rows": [ROWS[0], *[[row[0], row[1], row[2] + 1, row[3], row[4]] for row in ROWS[1:]]]}
    catalog = _catalog(name="First", more=(other,))
    families = [entry for entry in sheet_state(catalog, "q")["workbook"] if "merges tabs" in entry]
    assert families and families[0]["tab"] == "First + Second" and families[0]["merges tabs"] == ["First", "Second"]


def test_a_workbook_of_several_tabs_names_the_tab_in_view() -> None:
    """Data tables on two tabs: the description names the tab in view, the client's active sheet when it is one of them,
    else the first data table's tab, and the convention; both records carry it. One tab: the description is unchanged."""
    staff = {"name": "Staff", "rows": [["Name", "Team", "Hours"], ["Ana", "Blue", 12.0], ["Bo", "Red", 7.0], ["Cy", "Blue", 9.0]]}
    catalog = _catalog(more=(staff,))
    state = sheet_state(catalog, "q")
    assert list(state) == ["question", "workbook", "tab in view", "convention"] and state["tab in view"] == "Orders"
    assert state["convention"] == TAB_IN_VIEW_CONVENTION and state["workbook"] == sheet_state(_catalog(), "q")["workbook"] + state["workbook"][1:]
    assert sheet_state(catalog, "q", "Staff")["tab in view"] == "Staff" and sheet_state(catalog, "q", "Chart 1")["tab in view"] == "Orders"
    assert "tab in view" not in sheet_state(_catalog(), "q", "Orders")
    named = _stock_reading("hours of the blue team", catalog)
    assert reading_record("hours of the blue team", named, catalog, "Staff").state["tab in view"] == "Staff"
    assert choice_record(catalog, "q", [("r", [(1,)])], "Staff")[0]["tab in view"] == "Staff"


def test_one_rule_says_which_tab_a_question_asks_about() -> None:
    """The reading, the choice and the retry are told one rule for which tab a question asks about, and it sends a question
    that writes a column to the only tab that has it. The rule spoke of a question that names no tab alone, so the open tab
    answered from a column of like meaning: "What is the total amount?" with Orders open added up its Revenue (1,146.55),
    and the only Amount stands on Q1/Q2 (75.41), marked likely correct (production, 2026-12-25)."""
    from engine.retry import SYSTEM

    assert "the only tab that has the column it names" in TAB_IN_VIEW_CONVENTION
    assert SYSTEM.count(TAB_IN_VIEW_CONVENTION) == 1 and "the tab in view when one is named" not in SYSTEM, SYSTEM


def test_a_column_only_another_tab_has_is_asked_of_that_tab() -> None:
    """The kept measurement of regress/tab_cases.py's questions (regress/run_dev_decisions.py --sets tabs) answers every
    question that writes another tab's column or value from that tab, and every one several tabs could answer alike from
    the open tab. Before 2026-12-25, 9 of these 75 were answered from the open tab's column of like meaning."""
    from regress.run_dev_decisions import pick_right, reference
    from regress.tab_cases import cases

    held = reference("tabs")
    asked = {f"tabs{at}": case for at, case in enumerate(cases())}
    assert set(held) == set(asked), "the kept measurement is not of these questions"
    wrong = [(case.view, case.question) for key, case in asked.items() if case.family in ("other", "alike") and not pick_right(held[key])]
    assert not wrong, wrong


def test_a_question_that_says_its_day_is_answered_from_the_dates_it_counts_from_it() -> None:
    """The kept measurement of regress/dated_cases.py's questions (regress/run_dev_decisions.py --sets dated) answers
    every one that counts a period from the day it is asked on, or counts the year of a date it names, from those dates,
    and every one that names no date, or writes its year, from the rows it did. Before 2026-12-26 "last month" was that
    month of any year and "this week" two of the days its lines hold: 89 of the 138 counted periods were answered wrong."""
    from regress.dated_cases import cases
    from regress.run_dev_decisions import pick_right, reference

    held = reference("dated")
    asked = {f"dated{at}": case for at, case in enumerate(cases())}
    assert set(held) == set(asked), "the kept measurement is not of these questions"
    sure = ("counted", "beside", "none", "written", "rows")
    wrong = [(case.workbook, case.question) for key, case in asked.items() if case.family in sure and not pick_right(held[key])]
    assert not wrong, wrong


def test_the_dated_set_holds_an_answer_to_the_period_asked() -> None:
    """regress/eval_sets.py ``dated``: groups and names are right where they are the key's and no other, since a group or
    a name of another month shows the period was not kept; the other way a person counts a week is right beside the key."""
    from regress import eval_sets
    from regress.dated_cases import cases

    held = {(case.workbook, case.question.split("?")[0]): (case, item) for case, item in zip(cases(), eval_sets.dated())}
    case, areas = held["bakery 2026-12-26", "How many orders came from each area last month"]
    rows = [[area, figure] for area, figure in case.expected[1].items()]
    assert areas.grade(rows) and not areas.grade([*rows, ["Harbour", 1]]) and not areas.grade([[area, figure + 1] for area, figure in rows])
    case, names = held["clinic 2026-12-26", "Who has an appointment today"]
    rows = [[name] for name in case.expected[1]]
    assert names.grade(rows) and not names.grade([*rows, ["Nobody Else"]]) and not names.grade(rows[1:])
    case, week = held["clinic 2026-12-26", "How many appointments are there this week"]
    monday, sunday = case.expected[1], case.also[0][1]
    assert monday != sunday and week.grade([[monday]]) and not week.grade([[sunday]]) and week.alternate([[sunday]]), (monday, sunday)
    assert not week.alternate([[monday + sunday]])


def test_reading_record_offers_each_slot_its_coordinates() -> None:
    catalog = _catalog()
    named = _stock_reading("total amount for East in 2024", catalog)
    record = reading_record("total amount for East in 2024", named, catalog)
    for slot, mapping in record.options.items():
        criteria = record.questions[slot]["criteria"]
        assert set(mapping) <= set(criteria) and all(name.startswith(f"{slot}:") for name in mapping.values()), slot
        assert list(mapping) == [f"o{at:02d}" for at in range(len(mapping))], slot
    assert NONE in record.questions["value"]["criteria"] and NONE in record.questions["measure"]["criteria"] and NONE not in record.questions["form"]["criteria"]
    values = list(record.options["value"].values())
    assert len(values) == len(set(values)) and all(name == name.casefold() for name in values), "each value once, on the folded coordinate"
    assert any(text.endswith("= 'East'") for text in record.questions["value"]["criteria"].values()), "a value reads with the sheet's spelling"
    assert {"stated_number", "stated_period", "stated_year", "value_count", "row_formula"} <= set(record.questions)
    assert "written_day" not in record.questions, "the question writes no day number"
    assert record.numbers["o03"] == coordinate(SLOT_NUMBER, "3") and record.counted and len(record.percent) == 3
    assert any(name == coordinate(SLOT_PERIOD, "2024-q1") for name in record.periods.values())


def test_a_value_the_question_names_is_offered_past_the_options() -> None:
    """"How many Jaguar XK 120s have been ordered in total" was 972, the orders of a bus, where 949 is right: the stock
    reading's best 160 values, by meaning, were short codes, "1949 Jaguar XK 120" was the 436th, and the API, offered no
    such car, named one by its code (the generated sweep, 2026-12-25). Past the options, a value the question names is
    offered too: its words tell more than half of what the value's words tell. Contrast: a value offered already, in
    another spelling, is not offered twice. Negative: a value that shares its lesser words with the question ("the
    Mayflower" for "the", a day of 2004 for the year, a long note for one word of it) is not named by it, and a question
    that names none adds none."""
    from dataclasses import replace

    from engine.program import closed
    from engine.program.semantics import fold
    makes = ("Alpine", "Bugatti", "Citroen", "Dodge", "Ford", "Honda", "Lancia", "Mazda", "Opel", "Porsche", "Renault", "Saab", "Toyota", "Volvo")
    models = [f"{1930 + at % 60} {makes[at % 14]} {'ABCDEFGHIJKLMNOPQRST'[at % 20]}{at}" for at in range(230)]
    models[117] = "1949 Jaguar XK 120"
    rows = [["Code", "Model", "Ship", "Day", "Remark", "Sold"],
            *([f"S{10 + at % 90}_{1000 + at}", model, f"The {makes[at % 14]} {at}", f"2004-{1 + at % 12:02d}-{1 + at % 28:02d}",
               f"{makes[at % 13]} buyer {'ABCDEFGHIJKLMNOPQRSTUVWXYZ'[at % 26]} ordered this one by phone and asked for a second look at the colour before we ship it to the depot in bay {at % 7}", 3 + at % 50] for at, model in enumerate(models))]
    catalog = _catalog(rows)
    table = catalog.tables[0]
    question = "how many Jaguar XK 120s have been ordered in total"
    named = _stock_reading(question, catalog)
    held = f"value:{table.id}.1=1949 jaguar xk 120"
    lower = {name: (score * 0.001 if fold(name.partition("=")[2]) == "1949 jaguar xk 120" else score) for name, score in named.reading.scores.items()}
    ranked = sorted((name for name in lower if name.startswith("value:")), key=lambda name: -lower[name])
    assert [fold(name.partition("=")[2]) for name in ranked].index("1949 jaguar xk 120") >= closed.VALUE_OPTIONS_MOST, len(ranked)
    record = reading_record(question, replace(named, reading=replace(named.reading, scores=lower)), catalog)
    assert held in record.options["value"].values()
    assert len(record.options["value"]) <= closed.VALUE_OPTIONS_MOST + closed.WRITTEN_VALUES_MOST
    left = [name.split(":", 1)[1] for name in ranked]
    written = lambda asked, offered=(): [fold(rest.partition("=")[2]) for rest in closed._written_values(asked, list(offered), left, catalog)]     # noqa: E731
    assert written(question)[0] == "1949 jaguar xk 120" and all("120" in value for value in written(question)), written(question)
    for spelling in ("1949 Jaguar XK 120", "1949 jaguar xk 120"):
        assert "1949 jaguar xk 120" not in written(question, [f"{table.id}.1={spelling}"]), "offered already"
    for other in ("how many were sold on the last day", "how many orders were there in 2004", "how many were ordered by phone", "what is the total sold"):
        assert written(other) == [], (other, written(other))


def test_written_day_questions_need_a_year_and_a_day_number() -> None:
    catalog = _catalog()
    named = _stock_reading("orders before March 10, 2024", catalog)
    record = reading_record("orders before March 10, 2024", named, catalog)
    assert "written_day" in record.questions and "date_relation" in record.questions
    assert record.days["d000"] == "2024-01-10" and len(record.days) == 12


def test_a_year_written_with_letters_offers_the_ten_or_hundred_years_it_begins() -> None:
    """"How many orders in the 1970s", "parishes founded in the 1800's": 44 of WikiTableQuestions' 11,321 training
    questions outside dev name ten or a hundred years by the year they begin, written with letters glued on, which read
    as an amount (1970) or nothing (1800 is no year the reader reads alone). Such a year reads as a period, never an
    amount, and the stated period offers the ten years it begins and, ending in 00, the hundred, for the API to choose;
    a year written alone is offered no span of years it begins."""
    catalog = _catalog()
    def spans(question):
        named = _stock_reading(question, catalog)
        assert not any(name.startswith(f"{SLOT_NUMBER}:") and name.split(":", 1)[1][:2] in ("18", "19") for name in named.reading.scores), "no amount"
        return set(reading_record(question, named, catalog).periods.values())
    assert coordinate(SLOT_PERIOD, "1970-01-01..1979-12-31") in spans("how many orders were placed in the 1970s?")
    eighteen = spans("how many orders in the 1800's?")
    assert {coordinate(SLOT_PERIOD, "1800-01-01..1809-12-31"), coordinate(SLOT_PERIOD, "1800-01-01..1899-12-31")} <= eighteen
    assert not any(name.endswith("..2029-12-31") or name.endswith("..2119-12-31") for name in spans("orders in 2020"))


DATED = [["Order", "Submitted", "Area"], ["a", "2023-02-10", "East"], ["b", "2024-02-11", "West"], ["c", "2024-02-29", "East"],
         ["d", "2024-03-12", "West"], ["e", "2024-03-18", "East"], ["f", "2024-03-19", "North"], ["g", "2024-01-30", "West"]]


def _dated(question, rows=DATED, day=0.97, choose=None, **favoured):
    """An answer to ``question`` over dated orders, a count the reading is sure of, where the asked-on call favours the
    options whose words ``favoured`` begins ({field: words}, or {field: {words: probability}}), or none; with the bodies
    sent. The choice takes the first line it lists, or what ``choose`` says of the list it is asked on."""
    def rule(name, asked, state):
        if name == "asked_on":
            return {"d00": day}
        if name in favoured:
            held = favoured[name] if isinstance(favoured[name], dict) else {favoured[name]: 0.96}
            return {next(option for option, words in asked["criteria"].items() if words.startswith(begun) or option == begun): p for begun, p in held.items()}
        if name.startswith("counted_"):
            return {NONE: 0.96}
        if name == "reading":
            return choose(asked) if choose is not None else {next(option for option in asked["criteria"] if option != NONE): 0.8}
        wanted = {"form": "agg", "aggregate": "count", "answer_type": "number"}
        if name in wanted and _option(asked, wanted[name]) is not None:
            return {_option(asked, wanted[name]): 0.95}
        return {NONE: 0.95} if NONE in asked["criteria"] else {}
    _use_fake_reader()
    prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(rows)))
    transport = FakeTransport(rule)
    said = _with_transport(transport, lambda: answer(question, prepared, RequestTables(prepared.catalog)))
    return said, transport.bodies


def _days_in_words(span: str) -> str:
    """A stretch of days as a reading says it: "is up to 2024-03-18" of one with no first day."""
    first, _dots, last = span.partition("..")
    return f"is up to {last}" if first == "0001-01-01" else f"is from {first} on" if last == "9999-12-31" else f"falls in {span}"


def test_a_period_counted_from_the_day_a_question_is_asked_on_is_its_range_of_dates() -> None:
    """"How many orders came in last month? Today is Saturday, 2026-12-26." (a form's questions through the API,
    2026-12-26) answered 4, likely correct; right is 3. The question's one date was the day it was asked on, and
    nothing read a period from it: the period question offered "month 11 of any year" alone, which counted the
    November of the year before too. Where a question writes a day, the API says whether that day is today and which
    days it counts from it, and the engine works out their dates: a month, a week, the days up to it. The day itself is
    then no condition on the rows."""
    for named, more, read, count in (("last month", {}, "2024-02", 2), ("this month", {}, "2024-03", 3), ("yesterday", {}, "2024-03-18", 1),
                                     ("this year", {}, "2024", 6), ("last year", {}, "2023", 1), ("last week", {}, "2024-03-11..2024-03-17", 1),
                                     ("a number of days up to today", {"counted_many": "8"}, "2024-03-12..2024-03-19", 3),
                                     ("every day before today", {}, "0001-01-01..2024-03-18", 6),
                                     ("last month", {"counted_side": "every day from their first on"}, "2024-02-01..9999-12-31", 5),
                                     ("this week", {"counted_side": "every day before them"}, "0001-01-01..2024-03-17", 5),
                                     ("a day of the week before today", {"counted_weekday": "Tuesday", "counted_side": "every day from"}, "2024-03-12..9999-12-31", 3)):
        said, bodies = _dated("How many orders came in then? Today is Tuesday, 2024-03-19.", counted_days=named, **more)
        assert said.rows == ((float(count),),) or said.rows == ((count,),), (named, said.rows, said.read_as)
        assert f"Submitted {_days_in_words(read)}" in said.read_as, (named, said.read_as)
        assert not any("any year" in words for body in bodies for asked in body["questions"].values() for words in asked["criteria"].values()), named
    # a day the rows are kept by stays one, whatever the call says of the days counted from today: no day is today's
    said, bodies = _dated("How many orders came in on 2024-03-19?", day=0.02, counted_days="last month")
    assert "Submitted falls in 2024-02" not in said.read_as and any("before 2024-03-19" in words for body in bodies for asked in body["questions"].values() for words in asked["criteria"].values())
    # today's date with nothing counted from it: no condition on it, and a month named by its name is asked as before
    said, bodies = _dated("How many orders came in in February? Today is Tuesday, 2024-03-19.")
    assert "2024-03-19" not in said.read_as and any(words == "month 02 of any year" for body in bodies for asked in body["questions"].values() for words in asked["criteria"].values())


def test_a_line_the_question_does_not_ask_for_is_left_out_of_the_answer_served() -> None:
    """"How many orders came in today?", with one order that day, was read as "Submitted at falls in 2026-12-26 and on
    the line 'b10 2026-12-26 requested jonas berg ...'" (a bakery's responses through the API, 2026-12-26). The line
    question offers every line of a short sheet, and its answer is read against an even share of the options: of 57, a
    line at 0.028 joined the reading though none stood at 0.967. A line the other conditions keep alone already, and
    that the call holds no likelier than none, is left out of the program and the words served. The choice is asked as
    before, on the list as it was, and the rows and the mark are the same. A line the call does hold stays."""
    rows = [DATED[0], *([f"o{at}", str(dt.date(2024, 2, 1) + at * dt.timedelta(days=1)), ("East", "West", "North")[at % 3]] for at in range(40))]
    line, wrong, calls = "line 'o19 2024-02-20", [], set()
    for held, pinned in (({line: 0.06, "none": 0.93}, False), ({line: 0.4, "none": 0.55}, False), ({line: 0.9, "none": 0.05}, True)):
        said, bodies = _dated("How many orders came in today? Today is Tuesday, 2024-02-20.", rows=rows, counted_days="today", line=held)
        chosen_from = next(body["questions"]["reading"]["criteria"] for body in bodies if "reading" in body["questions"])
        calls.add(len(bodies))
        served = next(one for one in said.decided if one.listing == said.listing)     # the list it was chosen from, as a record keeps it
        if (said.rows != ((1,),) or ("on the line" in said.read_as) != pinned or "Submitted falls in 2024-02-20" not in said.read_as
                or "on the line" not in chosen_from["r00"] or said.listed_programs[said.pick] != said.program or said.listed_read_as[said.pick] != said.read_as
                or served.programs[said.pick] != said.program or served.lines[said.pick] != said.read_as):
            wrong.append((held, said.rows, said.read_as))
    assert not wrong and len(calls) == 1, (wrong, calls)


def test_a_line_the_question_does_not_ask_for_is_left_out_of_a_later_list_that_serves() -> None:
    """The line of the test above, where a later list serves: the question names a weekday, which the later list alone
    reads, and the choice names none of the stock list's readings. The line is left out of the later list's pick as it
    is out of the stock list's, and the decision kept of that list (Answer.decided: what a dev record keeps and the mark
    is fitted on) holds the program and the words served. A line the call holds stays there too."""
    rows = [DATED[0], *([f"o{at}", str(dt.date(2024, 2, 1) + at * dt.timedelta(days=1)), ("East", "West", "North")[at % 3]] for at in range(40))]
    line, wrong = "line 'o19 2024-02-20", []

    def choose(asked):
        """The first reading of a list that holds the weekday; none of a list that does not."""
        later = any("falls on a Tuesday" in words for words in asked["criteria"].values())
        return {next(option for option in asked["criteria"] if option != NONE): 0.9} if later else {NONE: 0.9}
    for held, pinned in (({line: 0.06, "none": 0.93}, False), ({line: 0.9, "none": 0.05}, True)):
        said, _bodies = _dated("How many orders came in on Tuesdays? Today is Tuesday, 2024-02-20.", rows=rows, choose=choose,
                               counted_days="today", line=held, weekday="Tuesday")
        served = next(one for one in said.decided if one.listing == said.listing)
        if (said.listing != LATE or said.rows != ((1,),) or ("on the line" in said.read_as) != pinned or "falls on a Tuesday" not in said.read_as
                or said.listed_programs[said.pick] != said.program or said.listed_read_as[said.pick] != said.read_as
                or served.programs[said.pick] != said.program or served.lines[said.pick] != said.read_as):
            wrong.append((held, said.listing, said.rows, said.read_as))
    assert not wrong, wrong


def test_a_date_without_a_year_is_one_near_the_day_the_question_is_asked_on() -> None:
    """"How many orders came in in November? Today is Saturday, 2026-12-26." was offered November of any year alone and
    counted two of them, marked likely correct (2026-12-26). Where a question says its day, a month, a quarter or a day
    written without a year is offered as the last of its name before that day and the next after it, with the one the day
    stands in ("last December" and "this December" asked in December), beside any year's; beside a year it counts from
    that day, as that year's; and beside another period it counts, not at all, unless it calls a month by its name
    ("last June" asked in June was read as the month before it, May). A question that writes its day twice says it of
    its rows too."""
    from engine.program.closed import AskedOn
    near = AskedOn("2024-03-19", {})
    words = dict(near.months())
    names = list(words)
    assert len(names) == 37 and {"2023-11", "2024-11", "2023-03", "2024-03", "2025-03", "2024-02", "2025-02", "2023-q1", "2024-q1", "2025-q1", "2023-q2", "2024-q2"} <= set(names)
    assert "2023-02" not in names, "a month nearer than the last one before today"
    assert words["2024-03"] == "2024-03: the month 3 today stands in" and words["2023-03"] == "2023-03: the last month 3 before that one" and words["2023-q4"] == "2023-Q4: the last quarter 4 before today"
    assert words["2024-03-19..2024-03-31"] == "2024-03 from today on: the rest of it" and words["2024-01-01..2024-03-19"] == "2024-Q1 up to today: so far in it"
    assert near.days_of([18]) == sorted([f"2024-{m:02d}-18" for m in range(1, 13)] + [f"2025-{m:02d}-18" for m in range(1, 4)] + [f"2023-{m:02d}-18" for m in range(4, 13)])
    assert [day for day in near.days_of([29, 31]) if day[5:7] == "02"] == ["2024-02-29", "2028-02-29"] and "2024-04-31" not in near.days_of([31])
    last_year = AskedOn("2024-03-19", {"period:2023": 5.0}, ("2023",), False)
    assert [name for name, _ in last_year.months()] == [f"2023-{m:02d}" for m in range(1, 13)] + [f"2023-q{q}" for q in range(1, 5)]
    assert last_year.days_of([18]) == [f"2023-{m:02d}-18" for m in range(1, 13)]
    either = dict(AskedOn("2024-03-19", {}, ("2023",), True).months())
    assert either["2023-02"] == "2023-02" and "2024-02" in either and len(either) == 39, "the year it counts and the nearest, where either can be meant"
    counted = AskedOn("2024-03-19", {"period:2024-02": 5.0}, (), False)
    assert counted.months() == [] and counted.days_of([18]) == []

    def offered(question, **favoured):
        said, bodies = _dated(question, **favoured)
        return said, {name: list(asked["criteria"].values()) for body in bodies for name, asked in body["questions"].items()}
    said, asked = offered("How many orders came in in February? Today is Tuesday, 2024-03-19.", stated_period="2024-02:")
    assert "Submitted falls in 2024-02" in said.read_as and [row[0] for row in said.rows] == [2], (said.read_as, said.rows)
    assert "month 02 of any year" in asked["stated_period"] and "date_relation" in asked and "written_day" not in asked
    said, asked = offered("How many orders came in in February last year? Today is Tuesday, 2024-03-19.", counted_days="last year", stated_period="2023-02")
    assert "month 02 of any year" not in asked["stated_period"] and "2024-02" not in asked["stated_period"] and "Submitted falls in 2023-02" in said.read_as, said.read_as
    assert "stated_period" not in offered("How many orders came in last month? Today is Tuesday, 2024-03-19.", counted_days="last month")[1]
    assert "2024-03-12" in offered("How many orders came in on March 12? Today is Tuesday, 2024-03-19.")[1]["written_day"]
    many = [day for day in offered("How many orders came in on March 1, 2, 4, 5, 6, 7, 8, 11, 12, 13, 14, 15 and 18? Today is Tuesday, 2024-03-19.")[1]["written_day"] if day[:2] == "20"]
    months = {number: {day[5:7] for day in many if day[8:] == number} for number in {day[8:] for day in many}}
    assert len(many) <= 240 and len(months) >= 9 and all(len(held) == 12 for held in months.values()), "every month of as many of the numbers as the options hold, not some months of all"
    said, asked = offered("How many orders came in on 2024-03-19? Today is Tuesday, 2024-03-19.")
    assert any("Submitted is \"2024-03-19\"" in line for line in said.listed_read_as) and "before 2024-03-19, that day not included" in asked["stated_period"], said.listed_read_as[:4]


def test_a_day_held_both_kept_and_left_out_is_asked_about() -> None:
    """"How many people have joined since 2023-10-18?" left that day out, marked very likely correct, as "since December
    17" did: 30 of 72 such questions were wrong, and no other wording (2026-12-26). The reading call read since as "after"
    a little more often than as "from", and where both joined the reading the choice took the days after. A day held
    both ways is asked about by itself, "in" or "out" decides, and one of the two is read. Where the call holds it one
    way nothing more is asked, and the reading call's body is the same either way."""
    def spans(question, side=None, **favoured):
        more = {f"side_{at}": words for at, words in enumerate(side.split())} if side else {}
        said, bodies = _dated(question, day=0.97 if "Today is" in question else 0.0, **favoured, **more)
        asked = [body for body in bodies if any(name.startswith("side_") for name in body["questions"])]
        reading_calls = [body for body in bodies if "stated_period" in body["questions"]]
        named = [held for line in said.listed_read_as for held in re.findall(r"Submitted (?:falls in (\S+)|is from (\S+) on\b|is up to (\S+))", line)]     # an open period in words
        return {span or (f"{since}..{last}" if since else f"{first}..{until}") for span, since, until in named}, asked, reading_calls

    in_digits, first, last = "How many orders came in since 2024-03-12?", "0001-01-01", "9999-12-31"
    kept, left, silent = "from 2024-03-12 on, that day included", "after 2024-03-12, that day not included", {"no such period": 0.01}
    from_it, past_it = f"2024-03-12..{last}", f"2024-03-13..{last}"
    silent_before = {"before 2024-03-12": 0.001, "up to 2024-03-12": 0.001} | silent
    both = {kept: 0.35, left: 0.6} | silent_before
    read, asked, calls = spans(in_digits, "yes", stated_period=both)
    assert from_it in read and past_it not in read, read
    assert [json.loads(body["input"][len("STATE:\n"):]) for body in asked] == [{"question": in_digits}] and list(asked[0]["questions"]) == ["side_0"], asked
    assert "Since 2024-03-12, from 2024-03-12 on" in asked[0]["questions"]["side_0"]["instructions"], asked
    read, _asked, _calls = spans(in_digits, "no", stated_period=both)
    assert past_it in read and from_it not in read, read
    read, asked, _calls = spans(in_digits, stated_period=both)
    assert past_it in read and from_it not in read and len(asked) == 1, "where the side call holds neither, the reading's own likelier side"
    read, asked, alone = spans(in_digits, "no", stated_period={kept: 0.95, left: 0.005} | silent_before)
    assert from_it in read and past_it not in read and not asked and alone == calls, "held one way, nothing more is asked"
    # each of two days is asked about by itself
    read, asked, _calls = spans("How many orders came in after 2024-02-11 and before 2024-03-18?", "no yes",
                                stated_period={f"{side} {day}": p for day, held in (("2024-02-11", 0.12), ("2024-03-18", 0.35)) for side, p in (("before", held), ("up to", held + 0.02), ("from", 0.001), ("after", 0.001))} | silent)
    assert len(asked) == 1 and list(asked[0]["questions"]) == ["side_0", "side_1"], asked
    assert f"{first}..2024-02-10" in read and f"{first}..2024-03-18" in read and not read & {f"{first}..2024-02-11", f"{first}..2024-03-17"}, read

    # a day or a month written as a word: the relation's two options, by the day it is about
    in_words, none = " Today is Tuesday, 2024-03-19.", "no date is restricted that way"
    for one, other, side, want in (("after", "from", "yes", from_it), ("from", "after", "no", past_it), ("before", "until", "yes", f"{first}..2024-03-12"), ("until", "before", "no", f"{first}..2024-03-11")):
        read, asked, _calls = spans(f"How many orders came in {one} March 12?" + in_words, side, written_day="2024-03-12", date_relation={one: 0.6, other: 0.3, none: 0.01})
        assert want in read and len(asked) == 1, (one, other, side, read)
    # "since February", asked in March: March so far begins where the days after February do, and is that misreading with
    # an end; a month further on is another one the question names
    february = {"2024-02": 0.4, "2024-03 up to today": 0.35, "2024-03:": 0.1} | silent
    relation = {"after": 0.7, "from": 0.2, none: 0.01}
    read, _asked, _calls = spans("How many orders have come in since February?" + in_words, "yes", stated_period=february, date_relation=relation)
    assert f"2024-02-01..{last}" in read and not read & {"2024-03-01..2024-03-19", "2024-03", f"2024-03-01..{last}"}, read
    read, _asked, _calls = spans("How many orders have come in after February?" + in_words, "no", stated_period=february, date_relation=relation)
    assert f"2024-03-01..{last}" in read and "2024-03-01..2024-03-19" in read and f"2024-02-01..{last}" not in read, read
    read, _asked, _calls = spans("Of the orders since January, how many came in in March?" + in_words, "yes", stated_period={"2024-01": 0.5, "2024-03:": 0.4} | silent, date_relation=relation)
    assert "2024-03" in read, read


def test_the_side_calls_answer_shares_out_what_the_two_options_held() -> None:
    from engine.program.closed import SETTLED, side_record, sided_fields
    pairs = {"side_0": ("date_relation", "from", "after", "2024-03-12", ("o01",))}
    fields = {"date_relation": {"from": 0.2, "after": 0.7, "on": 0.06, NONE: 0.04}, "stated_period": {"o00": 0.5, "o01": 0.3, NONE: 0.2}}
    held = sided_fields(fields, pairs, {"side_0": {"in": 0.9, "out": 0.1, NONE: 0.0}})
    assert {option: round(p, 6) for option, p in held["date_relation"].items()} == {"from": 0.81, "after": 0.09, "on": 0.06, NONE: 0.04}, held
    assert held["stated_period"] == {"o00": 0.5, "o01": 0.0, NONE: 0.2} and fields["stated_period"]["o01"] == 0.3, "the reading call's own answers are not written over"
    assert held[SETTLED] == {"2024-03-12": 0.9} and SETTLED not in fields, "the day it settled, which names no line (decoder.line_compared_atoms)"
    held = sided_fields(fields, pairs, {"side_0": {"in": 0.1, "out": 0.9, NONE: 0.0}})
    assert held["date_relation"]["after"] > 0.8 > 0.1 > held["date_relation"]["from"] and held["stated_period"] == fields["stated_period"], held
    assert sided_fields(fields, pairs, {"side_0": {"in": 0.0, "out": 0.0, NONE: 1.0}}) == fields and sided_fields(fields, {}, {}) == fields
    # nothing to ask: no relation is asked, none is likeliest, or no day or month is named
    record = ReadingRecord({}, {}, {}, {}, {}, {"d000": "2024-03-12"}, {}, False, ())
    named, unsure = {"written_day": {"d000": 0.9, NONE: 0.1}}, {"from": 0.2, "after": 0.3, NONE: 0.1}
    asked = {**named, "date_relation": unsure}
    pairs = side_record("since March 12", record, asked)[2]
    assert pairs == {"side_0": ("date_relation", "from", "after", "2024-03-12", ())}
    # the relation asked and the period question not (a day written as a word over a workbook that offers no period): there
    # is no period beside the named day to take out, and it raised a KeyError
    held = sided_fields(asked, pairs, {"side_0": {"in": 0.9, "out": 0.1, NONE: 0.0}})
    assert "stated_period" not in held and held["date_relation"]["from"] > 0.4 > held["date_relation"]["after"] and held[SETTLED] == {"2024-03-12": 0.9}, held
    for fields in (named, {**named, "date_relation": {"from": 0.2, "after": 0.3, NONE: 0.5}}, {"written_day": {"d000": 0.1, NONE: 0.9}, "date_relation": unsure},
                   {**named, "date_relation": {"on": 0.5, "from": 0.2, "after": 0.2, NONE: 0.1}}):
        assert side_record("since March 12", record, fields) == ({}, {}, {}), fields


def test_a_day_without_a_year_is_no_cell_of_another_year() -> None:
    """"How many pick-ups on 20 Nov? Today is Wednesday, 2026-12-23." read the cells "2025-11-20" and "2026-11-20" both as
    what it names and counted two years, marked likely correct (2026-12-26). The day a question names without its year is
    one near its own; the same day of another year is offered only by a column that holds none of the near ones."""
    from engine.program.closed import AskedOn, without_other_years
    from engine.named.reader import NamedReading, QuestionRead
    from engine.program.scoring import Reading

    def kept(rows, question, asked):
        catalog = _catalog([["Order", "Submitted"], *rows])
        scores = {f"value:t0.1={day}": 0.8 for _order, day in rows} | {"value:t0.0=a": 0.5}
        read = without_other_years(NamedReading(QuestionRead(question, {}), Reading(scores)), question, catalog, asked)
        return sorted(name.split("=", 1)[1] for name in read.reading.scores)

    near = AskedOn("2026-12-23", {})
    rows = [["a", "2025-11-20"], ["b", "2026-11-20"], ["c", "2025-10-06"], ["d", "2026-12-01"]]
    assert kept(rows, "How many pick-ups on 20 Nov?", near) == ["2025-10-06", "2026-11-20", "2026-12-01", "a"]
    assert kept(rows, "How many pick-ups on October 6?", near) == ["2025-11-20", "2026-11-20", "2026-12-01", "a"], "a day the sheet spans and no row has"
    assert kept(rows, "How many pick-ups on 20 Nov?", AskedOn("2026-12-23", {"period:2025": 5.0}, ("2025",), False)) == ["2025-10-06", "2025-11-20", "2026-12-01", "a"]
    assert kept(rows[:1] + rows[2:3], "How many pick-ups on 20 Nov?", near) == ["2025-10-06", "2025-11-20", "a"], "a sheet of the year before alone"
    for question in ("How many pick-ups in November?", "How many cost over 45?"):
        assert len(kept(rows, question, near)) == 5, question


def test_a_question_that_writes_no_day_is_asked_as_before() -> None:
    """The asked-on call is one more round before the reading, for a question that writes a day in digits over a
    workbook that holds days or years, as it lies or in one of its layouts; every other question's calls are what they
    were."""
    from engine.program.closed import asked_on_record
    for question in ("How many orders came in last month?", "total amount for East in 2024", "orders before March 10, 2024", "orders in 2024-03"):
        assert asked_on_record(question, _catalog(DATED)) == ({}, {}, {}), question
        assert not any("asked_on" in body["questions"] for body in _dated(question)[1]), question
    dated = "How many orders came in last month? Today is Tuesday, 2024-03-19."
    assert asked_on_record(dated, _catalog([[row[0], row[2]] for row in DATED])) == ({}, {}, {}), "no column of days to count"
    state, questions, mapping = asked_on_record(dated, _catalog(DATED))
    assert state == {"question": dated} and set(questions) == {"asked_on", "counted_days", "counted_many", "counted_side", "counted_weekday"} and mapping == {"d00": "2024-03-19"}
    dateless, years = _catalog([[row[0], row[2]] for row in DATED]), _catalog([["Order", "Year"], ["a", 2021.0], ["b", 2022.0], ["c", 2024.0]])
    assert asked_on_record(dated, dateless, [dateless]) == ({}, {}, {}) and asked_on_record(dated, dateless, [dateless, _catalog(DATED)]) == asked_on_record(dated, dateless, [years]) == (state, questions, mapping), "of its own catalog or a layout's"


def test_the_day_a_question_is_asked_on_is_asked_once_for_every_layout() -> None:
    """Each layout a sheet is read in asked for itself which day the question is asked on: one round more before each, and
    two layouts could count "last month" from two days (until 2026-12-26). It is asked once, before any layout is read, and
    the sheet as it lies and laid out by its columns hold the same month of the same year. So it is of the stays alone,
    whose days are headings and a column of days only laid out by column: nobody asked there, and "last month" was no
    month at all (the same day). Contrastive: with no day written the layouts are read as many times and nothing is asked.
    Negative: left unanswered it ends the question, as the reading call does: no month would be the one meant; and of a
    sheet with a hall a column, which holds no day in any layout, nothing is asked."""
    stays = [["Room", "2024-01-30", "2024-02-11", "2024-02-29", "2024-03-12", "2024-03-18"], ["Hall", 4.0, 3.0, 7.0, 1.0, 2.0], ["Attic", 2.0, 5.0, 2.0, 8.0, 6.0], ["Cellar", 6.0, 1.0, 2.0, 4.0, 3.0]]
    visits = ({"name": "Visits", "rows": [["Visit", "Day", "Guests"], ["v1", "2023-02-10", 3.0], ["v2", "2024-02-11", 4.0], ["v3", "2024-02-29", 1.0], ["v4", "2024-03-12", 2.0], ["v5", "2024-01-30", 5.0]]},)
    _use_fake_reader()
    load = lambda rows, more=(): _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(rows, name="Stays", more=more)))     # noqa: E731
    prepared, alone, halls = load(stays, visits), load(stays), load([["Room", "North", "South", "East", "West", "Centre"], *stays[1:]])
    for held in (prepared, alone, halls):     # laid out here, so that the calls counted below are the questions' own
        assert "by column" in _with_transport(FakeTransport(lambda *a: {}), lambda: dict(held.arranged.items())), "a layout by column"     # noqa: B023
    reads = _counting_rule({"form": "agg", "aggregate": "sum", "answer_type": "number"}, {"asked_on": lambda asked: {"d00": 0.97}, "counted_days": lambda asked: {_option(asked, "last month"): 0.96}})

    def undecided(name, asked, state):
        """The reading, and a choice that takes none of the readings listed, so that every layout is read."""
        return {NONE: 0.6} if name == "reading" else reads(name, asked, state)
    question = "How many guests stayed last month?"
    of_visits, of_stays = 'the total of Guests on "Visits" where Day falls in 2024-02 -> answer: 5.0', 'the total of Hall plus Attic plus Cellar on "Stays by column" where A falls in 2024-02 -> answer: 20.0'
    for book, asked, calls, told in ((prepared, f"{question} Today is Tuesday, 2024-03-19.", 1, {of_visits, of_stays}), (prepared, question, 0, set()), (alone, f"{question} Today is Tuesday, 2024-03-19.", 1, {of_stays}), (alone, question, 0, set()),
                                     (halls, f"{question} Today is Tuesday, 2024-03-19.", 0, set())):
        transport = FakeTransport(undecided)
        said = _with_transport(transport, lambda: answer(asked, book, RequestTables(book.catalog)))     # noqa: B023
        assert [sum(name in body["questions"] for body in transport.bodies) for name in ("asked_on", "form")] == [calls, 2], (asked, "the two layouts read")
        lines = {line for _body, offered in _choice_bodies(transport) for line in offered}
        assert lines & {of_visits, of_stays} == told, (asked, lines & {of_visits, of_stays})
        assert said.tokens == 7 * len(transport.bodies), "each call's tokens once"
    silent = _Silent(undecided, "asked_on")
    try:
        _with_transport(silent, lambda: answer(f"{question} Today is Tuesday, 2024-03-19.", prepared, RequestTables(prepared.catalog)))
        raise AssertionError("a month counted from no day")
    except llm.LLMUnavailable:
        assert silent.left == 1


def test_a_period_counted_from_a_day_is_the_calendars() -> None:
    """Weeks begin on Monday, as the engine's days of the week do; a month back from the 31st ends on the month's last
    day; a number of units up to today ends with today; a day of the week is the last one before today or the first after
    it. Nothing is read past the calendar's ends. A side of a period is everything before it, up to its end, from its
    first day on or after it, or its own days up to today or from today on."""
    from engine.program.closed import COUNTED_OPTIONS, COUNTED_SIDES, asked_on, counted_period

    def option_of(words):
        return next(option for option, text in COUNTED_OPTIONS.items() if text.startswith(words))

    def period(day, words, many=1, weekday=None):
        span = counted_period(day, option_of(words), many, weekday)
        return span and span.name

    for day, words, many, want in (("2026-12-26", "this week", 1, "2026-12-21..2026-12-27"), ("2026-12-27", "this week", 1, "2026-12-21..2026-12-27"),
                                   ("2026-12-28", "last week", 1, "2026-12-21..2026-12-27"), ("2026-12-26", "next week", 1, "2026-12-28..2027-01-03"),
                                   ("2026-01-15", "last month", 1, "2025-12"), ("2026-12-31", "next month", 1, "2027-01"), ("2026-01-15", "last quarter", 1, "2025-q4"),
                                   ("2026-11-02", "next quarter", 1, "2027-q1"), ("2026-12-26", "next year", 1, "2027"),
                                   ("2026-12-26", "a number of days up to today", 7, "2026-12-20..2026-12-26"), ("2026-12-26", "a number of days up to today", 1, "2026-12-26"),
                                   ("2026-05-31", "a number of months up to today", 3, "2026-03-01..2026-05-31"), ("2024-02-29", "a number of years up to today", 1, "2023-03-01..2024-02-29"),
                                   ("2026-12-26", "a number of weeks from today on", 2, "2026-12-26..2027-01-08"), ("2026-12-26", "one day, a number of days before", 3, "2026-12-23"),
                                   ("2026-12-26", "every day more than a number of days", 30, "0001-01-01..2026-11-25"), ("2026-12-26", "today and every day after", 1, "2026-12-26..9999-12-31"),
                                   ("2026-12-26", "the month before last", 1, "2026-10"), ("2027-01-03", "last weekend", 1, "2026-12-26..2026-12-27"),
                                   ("2026-12-26", "one month, a number of months before", 2, "2026-10"), ("2026-12-26", "one week, a number of weeks after", 2, "2027-01-04..2027-01-10"),
                                   ("2026-12-26", "every day more than a number of weeks after", 2, "2027-01-10..9999-12-31"),
                                   ("0001-01-01", "yesterday", 1, None), ("9999-12-31", "next year", 1, None)):
        assert period(day, words, many) == want, (day, words, many, period(day, words, many))
    for day, words, weekday, want in (("2026-12-26", "a day of the week before", 5, "2026-12-25"), ("2026-12-28", "a day of the week before", 1, "2026-12-21"),
                                      ("2026-12-26", "a day of the week after", 5, "2027-01-01"), ("2026-12-26", "a day of the week after", None, None)):
        assert period(day, words, 1, weekday) == want, (day, words, weekday)

    def sided(words, side, day="2026-12-23"):
        fields = {"asked_on": {"d00": 0.99, NONE: 0.01}, "counted_days": {option_of(words): 0.97, NONE: 0.03}, "counted_side": {side: 0.9, NONE: 0.1}}
        return [name.split(":", 1)[1] for name in asked_on({"d00": day}, fields).periods]

    wanted = {"on": ["2026-12"], "before": ["0001-01-01..2026-11-30"], "until": ["0001-01-01..2026-12-31"], "from": ["2026-12-01..9999-12-31"],
              "after": ["2027-01-01..9999-12-31"], "so far": ["2026-12-01..2026-12-23"], "left": ["2026-12-23..2026-12-31"]}
    assert set(wanted) == set(COUNTED_SIDES) and {side: sided("this month", side) for side in COUNTED_SIDES} == wanted
    assert sided("last month", "left") == [] and sided("every day before today", "from") == ["0001-01-01..2026-12-22"], "one side of today takes no other"

    def read(ways, **more):
        fields = {"asked_on": {"d00": 0.99, NONE: 0.01}, "counted_days": {option_of(words): p for words, p in ways.items()} | {NONE: 0.02}, **more}
        held = asked_on({"d00": "2026-12-23"}, fields)
        return sorted(name.split(":", 1)[1] for name in held.periods), held.years, held.near

    by_name = "a month or a quarter by its own name"
    # both sides the API holds are read ("the bookings starting next month"), and one near none is not
    assert read({"next month": 0.95}, counted_side={"from": 0.53, "on": 0.42, "after": 0.005, NONE: 0.02})[0] == ["2027-01", "2027-01-01..9999-12-31"]
    # with the month or without it is one side of it, the likelier; and a way held under COUNTED_LEAST is no reading ("since
    # last month", 0.92, was answered over the past month, 0.02, and then over the days after the month, 2026-12-26)
    since_last = {"counted_side": {"from": 0.97, "after": 0.02, NONE: 0.005}, "counted_many": {"n1": 0.75, NONE: 0.2}}
    assert read({"last month": 0.92, "a number of months up to today": 0.03}, **since_last)[0] == ["2026-11-01..9999-12-31"]
    assert read({"last month": 0.92}, counted_side={"from": 0.02, "after": 0.97, NONE: 0.005})[0] == ["2026-12-01..9999-12-31"]
    assert read({"last month": 0.5, "this month": 0.45})[0] == ["2026-11", "2026-12"], "two months the question names are both read"
    # a unit alone is one of it ("in the past week"); a number of days is none without its number ("in recent days" was today)
    assert read({"a number of weeks up to today": 0.95})[0] == ["2026-12-17..2026-12-23"] and read({"a number of days up to today": 0.95})[0] == []
    # a month called by its name is none of the periods counted ("last June" asked in June was May), and the nearest of its name can be meant
    assert read({by_name: 0.5, "last month": 0.45}) == ([], (), True)
    assert read({by_name: 0.6, "last year": 0.3}) == ([], ("2025",), True), "the year it counts too"
    assert read({by_name: 0.04, "last month": 0.9}) == (["2026-11"], (), False) and read({}) == ([], (), True)


def test_a_sheet_without_days_or_years_asks_no_period() -> None:
    rows = [[row[0], row[1], row[2]] for row in ROWS]
    catalog = _catalog(rows)
    named = _stock_reading("total amount for East in 2024", catalog)
    record = reading_record("total amount for East in 2024", named, catalog)
    assert "stated_period" not in record.questions and "stated_year" not in record.questions and not record.periods and not record.years


def _torch():
    """torch, for a test of the bge-m3 source (VECTORS=bge-m3); Skipped where it is not installed (the Gemini
    Embedding 2 image installs no model stack)."""
    import importlib.util
    if importlib.util.find_spec("torch") is None:
        raise Skipped("needs torch (the bge-m3 source); the Gemini Embedding 2 image installs no model stack")
    import torch
    return torch


class Skipped(Exception):
    """A test that cannot run here, said so in the summary: never counted as passed."""


def test_a_list_of_numbers_is_read_from_each_rows_figure() -> None:
    """DataBench test, 2026-11-30: "list the three highest rebound totals" was answered "Andre Drummond 1247, Andre
    Drummond 1232, ..." and "list the entry counts for the attractions and automotive entities" "Attractions 12,
    Automotive 41", each row its name and then its figure, and the harness read each row's first cell: three right
    answers of the served run were graded wrong (069_Taxonomy/25, 074_Lift/27, 076_NBA/24). Where a list of numbers is
    asked, a row whose first cell is no number states its figure in its last number, as the fresh sets' number
    answers are read. A row that begins with a number reads as before, so a model told to put the answer first does.
    Since 2026-12-25 the figure is the result's first column of numbers, and reaches the comparison as the number it
    is (regress/answers.py)."""
    import importlib.util
    if importlib.util.find_spec("pandas") is None:
        raise Skipped("needs pandas (the DataBench comparison); the evaluation installs it, the engine image does not")
    from regress import eval_sets
    answers = eval_sets.databench_answers     # every way a result answers a gold, through the one answer reader (regress/answers.py)
    assert answers([["Andre Drummond", "1247", "1247.0"], ["DeAndre Jordan", "1171", "1171.0"]], "list[number]", "[1247, 1171]") == ["[1247.0, 1171.0]"]
    assert answers([["Attractions", 12], ["Automotive", 41]], "list[number]", "[12, 41]") == ["[12.0, 41.0]"]
    assert answers([[1247, "Andre Drummond"], [1171, "DeAndre Jordan"]], "list[number]", "[1247, 1171]") == ["[1247.0, 1171.0]"]
    assert answers([["Attractions", 12], ["Automotive", 41]], "list[category]", "['Attractions', 'Automotive']") == ["['Attractions', 'Automotive']"]
    assert answers([["Attractions", 12]], "number", "12") == [12.0] and answers([["Bench Press", "none"]], "list[number]", "[3]") == []
    grade = eval_sets.databench_grader("list[number]", "[12, 41]", official=True)
    assert grade([["Attractions", 12], ["Automotive", 41]]) and not grade([["Attractions", 13], ["Automotive", 41]])


def test_a_label_holding_a_digit_is_no_number() -> None:
    """DataBench dev 053_Patents/18 (the outside review of 2026-12-24): "Provide a list with the median number of claims
    for the B2 and S1 kinds separately" was answered B2 16 and S1 1, each row its kind and then its figure, and graded
    wrong: the reader took a cell for a number wherever its digits alone made one, so "B2" and "S1" were read as 2 and
    1, the answer [2, 1] against the gold [16, 1]. A cell is a number where the whole cell is one, as the sheet's own
    reader reads a cell (a currency mark before it, a "%" after it, thousands commas; regress/answers.py): a label
    holding a digit (a kind, a season "2021/22", a name "COVID-19") states its figure after it. A row that begins with
    a number, or a label with no figure beside it, reads as before. A percent answers as its fraction and as its
    figure."""
    import importlib.util
    if importlib.util.find_spec("pandas") is None:
        raise Skipped("needs pandas (the DataBench comparison); the evaluation installs it, the engine image does not")
    from regress import eval_sets
    answers = eval_sets.databench_answers
    assert answers([["B2", 16], ["S1", 1]], "list[number]", "[16, 1]") == ["[16.0, 1.0]"]
    assert answers([["2021/22", "4,120"], ["COVID-19", "12.5%"]], "list[number]", "[4120, 12.5]") == ["[4120.0, 0.125]", "[4120.0, 12.5]"]
    assert answers([["$1,247.50", "B2"], ["-3", "S1"]], "list[number]", "[1247.5, -3]") == ["[1247.5, -3.0]"]
    assert answers([["B2"], ["S1"]], "list[number]", "[2, 1]") == []     # labels alone state no number
    for official in (True, False):
        grade = eval_sets.databench_grader("list[number]", "[16, 1]", official=official)
        assert grade([["B2", 16], ["S1", 1]]) and not grade([["B2", 15], ["S1", 1]])


def test_every_fresh_set_is_read_as_a_client_sends_its_workbooks() -> None:
    """The judge half and the never-read set (prefixes fj/, fn/) were missing from run_public's fresh-set uploads, so a
    model alone on them (run_frozen --system) looked for their workbooks among WikiTableQuestions' tables and refused
    every question (2026-12-11). Every fresh set's prefix is one the frontier runner reads as the sidebar sends it."""
    import importlib.util
    if importlib.util.find_spec("pandas") is None:
        raise Skipped("needs pandas (regress.run_public); the evaluation installs it, the engine image does not")
    from regress import eval_sets, run_public
    routed = set(run_public.FROZEN_UPLOADS) | {prefix for prefix, _upload in run_public.OWN_SETS.values()}
    assert {f"{prefix}/" for prefix in eval_sets.FRESH_ROOTS} <= routed


def test_the_hitab_grader_reads_the_gold_list_at_its_decimals() -> None:
    """HiTab (the public benchmark's statistics row, 2026-12-02) rounds its computed answers: a ratio of 1.8461 is the
    gold 1.8, a percent 52.14 the gold 52.1, and 52.2 is not; the answer is the list of each row's first cell, a
    multiset of the gold's length, a text ignoring case."""
    from regress import eval_sets
    grade = eval_sets.hitab_grader([52.1])
    assert grade([[52.14]]) and grade([["52.1%"]]) and not grade([[52.2]]) and not grade([[52.1], [3.0]]) and not grade([])
    assert eval_sets.hitab_grader([1.8])([[1.8461, "ratio"]])
    pair = eval_sets.hitab_grader(["Africa", 34.8])
    assert pair([[34.8], ["africa"]]) and not pair([["africa"], ["africa"]])
    # "the percentages of women and of those aged 85 and over ... respectively": both values in one row, as a written
    # query gives them, or after the row's label; one of the two, or a single value, is still wrong
    both = eval_sets.hitab_grader([69.0, 67.9])
    assert both([["69.0", "67.9"]]) and both([["positive", 69, 67.9]]) and not both([["69"]]) and not both([[69.0, 12.0]])
    # a single value after its row's label is the answer, as on every other set (the one reader, 2026-12-25); a value
    # beside another row's is not
    assert eval_sets.hitab_grader([52.1])([["eastern ontario", 52.1]]) and not eval_sets.hitab_grader([52.1])([["east", 52.1], ["west", 3.0]])


def test_the_fresh_grader_takes_a_right_answer_in_the_sheets_own_form() -> None:
    """The data review of 2026-11-28: the grader read "Sep-23", the sheet's heading for September 2023, as the 23rd of
    September of this year and called a right answer wrong; and six keys have another answer as good as the key's,
    which a committed record (sets/fresh_dev/accepted.json) lists and the loader grades as each item's alternate. The
    key alone stays each item's own grade, and a served record says which of the two an answer met."""
    import importlib.util
    if importlib.util.find_spec("pandas") is None:
        raise Skipped("needs pandas (fresh dev's own normalizers); the evaluation installs it, the engine image does not")
    from regress import eval_sets
    import regress.run_dev_decisions as dev
    agree = eval_sets._dates_agree
    assert agree("Sep-23", "2023-09") and agree("2023-09-14", "2023-09") and not agree("Sep-22", "2023-09") and not agree("Oct-23", "2023-09") and not agree("23 Sep", "2023-09")
    assert agree("FY 2023", "2023") and agree(2023, "2023") and not agree("2023-24", "2023") and not agree("Q4 2023", "2023") and not agree("FY 2022", "2023")
    accepted = eval_sets.fresh_dev_accepted()
    items = {item.id: item for item in eval_sets.fresh_dev()}
    assert {key for key, item in items.items() if item.alternate is not None} == {f"fd/{key}" for key in accepted} and len(accepted) == 6
    fraction = items["fd/FD-0173"]
    assert not fraction.grade([[0.6973764490543014]]) and fraction.alternate([[0.6973764490543014]]) and fraction.grade([[69.73764490543014]]), "the key alone is unchanged"
    assert dev.graded(fraction, [[0.6973764490543014]]) and not dev.graded(fraction, [[0.5]])
    first = {"result": {"rows": [[0.6973764490543014]]}, "check": {"level": "likely_correct"}, "model": "own", "read_as": "x"}
    row = dev.served_row(fraction, "freshdev", first, first)
    assert row["first_right"] and not row["first_by_key"] and row["first_rows"] == [[0.6973764490543014]] and row["final_rows"] is None and not row["yes_no"]
    said = dev.served_row(fraction, "freshdev", {"result": {"rows": [["Yes"]]}}, {"result": {"rows": [["Yes"]]}})
    assert said["yes_no"] and not said["first_right"]
    asked = dev.served_row(fraction, "freshdev", {"clarify": True, "reason": "which one"}, {"clarify": True, "reason": "which one"})
    assert asked["first"] == "asked" and asked["first_rows"] == [] and not asked["yes_no"]
    summary = dev.served_summary([row, said, asked], {})
    assert summary["first_right"] == 1 and summary["by_key_alone"] == {"first_right": 0, "final_right": 0} and summary["yes_no"]["True"] == {"n": 1, "right": 0}
    assert set(row) - {"calls"} <= set(dev.SERVED_KEPT) and len(dev.kept_rows([[str(at) * 200] * 9 for at in range(9)])) == dev.SERVED_ROWS


def test_the_fresh_grader_reads_a_month_alone_in_the_year_the_question_fixes() -> None:
    """Fresh dev FD-0235 (the review of 2026-12-18): "In which month of 2026 did ... housing starts ... reach its
    peak?" was answered "March", and the grader refused it against its key 2026-03, the month alone carrying no year. A
    month named alone agrees with that month of the year the question fixes, the one year it names; a question that
    names no year, another year, two years or a span of two fixes none, and the month alone agrees with nothing."""
    import importlib.util
    if importlib.util.find_spec("pandas") is None:
        raise Skipped("needs pandas (fresh dev's own normalizers); the evaluation installs it, the engine image does not")
    from regress import eval_sets
    item = {item.id: item for item in eval_sets.fresh_dev()}["fd/FD-0235"]
    assert item.grade([["March"]]) and item.grade([["Mar"]]) and not item.grade([["April"]]) and item.grade([["2026-03"]])
    agree = eval_sets.fresh_agree
    asked = "In which month of 2026 did housing starts reach their peak?"
    assert agree("date", "March", "2026-03", question=asked) and agree("date", " march ", "2026-03", question=asked)
    assert not agree("date", "March", "2026-03"), "no question: no year"
    assert not agree("date", "March", "2026-03", question="In which month did housing starts reach their peak?"), "no year in the question"
    assert not agree("date", "March", "2026-03", question="In which month of 2025 did housing starts reach their peak?")
    assert not agree("date", "March", "2026-03", question="Between 2025 and 2026, in which month did housing starts peak?")
    assert not agree("date", "March", "2026-03", question="In which month of fiscal year 2025-26 did housing starts peak?")
    assert not agree("date", "March 2025", "2026-03", question=asked) and agree("date", "Mar-26", "2026-03") and agree("date", "2026-03-14", "2026-03")
    assert not agree("date", "March", "2026", question=asked), "a gold year takes no month"


def test_the_fresh_grader_names_months_in_english_wherever_it_runs() -> None:
    """The review of 2026-12-18: the grader read month names through strptime's %B and %b, which follow the process's
    locale, so under a German one it refused "March" for FD-0235 and "Oct-23" for October 2023, and took "Okt-23". The
    months are named in the grader itself (regress/eval_sets.py _MONTHS), in English, whatever locale it runs in."""
    import importlib.util
    import locale
    if importlib.util.find_spec("pandas") is None:
        raise Skipped("needs pandas (fresh dev's own normalizers); the evaluation installs it, the engine image does not")
    from regress import eval_sets
    item = {item.id: item for item in eval_sets.fresh_dev()}["fd/FD-0235"]
    saved = locale.setlocale(locale.LC_TIME)
    for name in ("de_DE.UTF-8", "de_DE", "de-DE", "German_Germany.1252"):
        try:
            locale.setlocale(locale.LC_TIME, name)
            break
        except locale.Error:
            continue
    try:
        assert item.grade([["March"]]) and item.grade([["mar"]]), "a month alone, in English, under any locale"
        assert eval_sets._dates_agree("Oct-23", "2023-10") and eval_sets._dates_agree("Sep-99", "1999-09")
        assert not eval_sets._dates_agree("Okt-23", "2023-10") and not item.grade([["März"]]), "no other language's months"
    finally:
        locale.setlocale(locale.LC_TIME, saved)


def test_the_stated_number_question_offers_the_fractions_a_share_is_compared_with() -> None:
    """"More than half" had no number: the stated-number question offered the whole numbers 0 to 20. It offers 0.25,
    0.5 and 0.75 too, on the decoder's own number coordinates (fresh dev, 2026-11-29)."""
    from engine.program.closed import stated_number_question
    questions: dict = {}
    mapping = stated_number_question(questions)
    criteria = questions["stated_number"]["criteria"]
    assert {mapping[option] for option in mapping if criteria[option] in ("0.25", "0.5", "0.75")} == {coordinate(SLOT_NUMBER, "0.25"), coordinate(SLOT_NUMBER, "0.5"), coordinate(SLOT_NUMBER, "0.75")}
    assert criteria["o00"] == "0" and criteria["o20"] == "20" and len(mapping) == 24


def test_a_number_under_a_magnitude_is_read_at_its_size() -> None:
    """Fresh dev as served, 2026-11-28: "more than one billion dollars in dental claims payments in 2024" was read as
    above 2024, and "reach or exceed one million people" as at least 1. The word reader reads "one million" at its
    number word. The order call asks which magnitude the question writes after a number; each number the reading holds
    below a thousand joins it again at that size, the number as written staying beside it."""
    from engine.program.closed import magnitude_scores, order_record
    assert "number_magnitude" in order_record("did it exceed one million")[1]
    number = lambda text: coordinate(SLOT_NUMBER, text)     # noqa: E731
    # a late reading ties each size to the number it was made from (sized:<size>=<number>; decoder._sizes_of)
    sized = lambda scores, **sizes: {name: score for stated, made in sizes.items() for size in made for name, score in (     # noqa: E731
        (number(size), scores[number(stated[1:].replace("_", "."))]), (coordinate(SLOT_SIZED, size, stated[1:].replace("_", ".")), scores[number(stated[1:].replace("_", "."))]))}
    held = {number("1"): 4.0, number("2024"): 8.0, number("40"): 0.3, number("7"): -1.0}
    assert magnitude_scores(held, {"g06": 0.9, NONE: 0.05}, {3, 6}) == {**held, number("1000"): 4.0, number("1"): 4.0, number("40000"): 0.3, number("40"): 0.3}, "the numbers it holds above zero, under a thousand, in each table's unit"
    # no table states a unit: the number at its full size and at each smaller unit of magnitude too (2026-12-22: "worth
    # more than 50 billion dollars" on net worths written in millions under the header "finalWorth" kept no line)
    assert magnitude_scores(held, {"g06": 0.9, NONE: 0.05}, late=True) == {**held, **sized(held, n1=("1000000", "1000"), n40=("40000000", "40000"))}
    assert magnitude_scores(held, {"g06": 0.9, NONE: 0.05}) == {**held, number("1000000"): 4.0, number("40000000"): 0.3}, "the stock reading: full size alone"
    assert magnitude_scores(held, {"g06": 0.2, NONE: 0.7}) == held and magnitude_scores(held, None) == held, "no magnitude likelier than none"
    half, fifty = {number("3.5"): 2.0}, {number("50"): 2.0}
    assert magnitude_scores(half, {"g09": 0.8, NONE: 0.1}, late=True) == {**half, **sized(half, n3_5=("3500000000", "3500000", "3500"))}
    assert magnitude_scores(fifty, {"g09": 0.8, NONE: 0.1}, {0}, late=True) == {**fifty, **sized(fifty, n50=("50000000000", "50000000", "50000"))}, "asked, and no table states one"
    assert magnitude_scores({number("5"): 2.0}, {"g03": 0.8, NONE: 0.1}) == {number("5"): 2.0, number("5000"): 2.0}, "thousands hold no smaller unit"
    assert magnitude_scores({number("1"): 4.0, number("1000"): 9.0}, {"g03": 0.9, NONE: 0.05})[number("1000")] == 9.0, "a number the reading already holds keeps its score"



def test_a_stated_magnitude_is_read_in_the_unit_a_table_writes_its_figures_in() -> None:
    """Fresh dev as the sidebar sends it, 2026-12-02: "number of general and selective sales tax lines over 100 million
    dollars in fiscal 2024" on Washington's "Fiscal Years 2020 to 2024 ($000)" compared the figures with 100,000,000
    (FD-0452; the sheet counts thousands: 100,000). When the workbook is prepared one call asks, per table with number
    columns, what unit of magnitude it writes its figures in, from its title and headers; a number the question states
    under a magnitude joins in each table's unit, at its full size only where a table writes figures in full.
    Negative: a tie or a likelier none is no unit, and a workbook asked nothing reads the number at its full size."""
    from engine.program.closed import magnitude_scores, scale_record, table_scales
    number = lambda text: coordinate(SLOT_NUMBER, text)     # noqa: E731
    millions = {"g06": 0.9, NONE: 0.05}
    assert set(magnitude_scores({number("100"): 1.0}, millions, {3})) == {number("100"), number("100000")}, "thousands only"
    assert set(magnitude_scores({number("100"): 1.0}, millions, {0, 3})) == {number("100"), number("100000"), number("100000000")}
    assert {name for name in magnitude_scores({number("100"): 1.0}, millions, late=True) if name.startswith("number:")} == {number("100"), number("100000000"), number("100000")}, "no unit asked: full size, and each smaller unit"
    assert set(magnitude_scores({number("2"): 1.0}, {"g12": 0.9, NONE: 0.05}, {6})) == {number("2"), number("2000000")}, "2 trillion in millions"
    rows = [["Fiscal Years 2020 to 2024 ($000)", "", ""], ["Source", "Fiscal Year 2023", "Fiscal Year 2024"],
            ["Retail Sales", 14884882.1, 14868951.78], ["Use", 1024292.19, 998305.9124], ["Cigarette", 273212.3389, 245525.7869]]
    catalog = Catalog.from_model(compile_workbook(_workbook(rows)))
    state, questions, keys = scale_record(catalog)
    assert list(questions) == ["s00"] and keys == {"s00": catalog.tables[0].id}
    assert state["tables"]["s00"]["title"] == "Fiscal Years 2020 to 2024 ($000)" and state["tables"]["s00"]["number columns"] == ["Fiscal Year 2023", "Fiscal Year 2024"]
    assert table_scales({"s00": {"g03": 0.8, NONE: 0.1}}, keys) == {catalog.tables[0].id: 3}
    assert table_scales({"s00": {"g03": 0.3, NONE: 0.6}}, keys) == {catalog.tables[0].id: 0}, "none likelier"
    assert table_scales({"s00": {option: 0.2 for option in ("g03", "g06", "g09", "g12", NONE)}}, keys) == {catalog.tables[0].id: 0}, "a tie is no unit"
    _use_fake_reader()
    prepared = _with_transport(FakeTransport(lambda name, question, state: {"g03": 0.9} if name.startswith("s") else {}), lambda: prepare(_workbook(rows)))
    assert prepared.scales == {prepared.catalog.tables[0].id: 3}

def test_a_columns_value_that_stands_for_its_others_is_read_once_at_the_workbooks_loading() -> None:
    """Fresh dev, 2026-12-16: a health portal's long table gives each county and year's fertility rate by the mother's
    age range, "Total" among the ranges. A rate's total is no sum of its groups, so the compiler held every Total line
    a record: "the average fertility rate across age groups" averaged it with them and "the number of age groups at 20
    or higher" counted it. Which value of a column stands for several of its others is the column's meaning: the
    loading asks it once per such column, one closed question a value, and compiles the tab again with the values
    the API holds likelier a group than a kind, their lines printed beside the lines they stand for."""
    from engine.program.closed import GROUP_VALUES_MOST, group_records, group_values
    rows = [["Year", "County", "Measure", "Age Range", "Rate"]]
    for year in (2021, 2022, 2023):
        for county in ("Albany", "Bronx", "Erie", "Kings"):
            rates = {"15-19": 9.5 + year % 3, "20-29": 61.2 + len(county), "30-39": 80.1 + year % 5, "40+": 12.4}
            rows += [[year, county, "Fertility Rate", age, rate] for age, rate in rates.items()]
            rows += [[year, county, "Fertility Rate", "Total", 48.3 + len(county)], [year, county, "Birth Rate", "Total", 10.9 + year % 4]]
    records = group_records(_catalog(rows))
    assert [(tab, col, list(keys.values())) for _state, _questions, tab, col, keys in records] == [
        ("Orders", 2, [("Albany",), ("Bronx",), ("Erie",), ("Kings",)]), ("Orders", 4, [("15-19",), ("20-29",), ("30-39",), ("40+",), ("Total",)])]
    state, questions, _tab, _col, keys = records[1]
    assert state == {"column": "Age Range", "values": {"v00": "15-19", "v01": "20-29", "v02": "30-39", "v03": "40+", "v04": "Total"}}
    assert list(questions) == list(keys) and all(set(question["criteria"]) == {"one", "group"} and key in question["instructions"] for key, question in questions.items())
    assert group_values({"v04": {"group": 0.9, "one": 0.1}, "v00": {"group": 0.2, "one": 0.8}}, keys) == {"Total": 0.9}, "with its probability"
    assert group_values({"v04": {"group": 0.5, "one": 0.5}}, keys) == {}, "as likely a kind: no group"
    # the values are keyed in their own order, not the lines': the sheet sorted another way asks the same bodies
    flipped = [rows[0]] + rows[:0:-1]
    assert [(state, questions) for state, questions, *_ in group_records(_catalog(flipped))] == [(state, questions) for state, questions, *_ in records]
    # a value past the characters shown keeps both its ends: two that differ only at their end stay two
    long = [["Year", "Group", "Rate"]]
    for year in (2021, 2022, 2023):
        long += [[year, name, 5.5 + at] for at, name in enumerate(("North", "South", "East", "All regions, " + "x" * 70 + " both sexes", "All regions, " + "x" * 70 + " men only"))]
    shown = list(group_records(_catalog(long))[0][0]["values"].values())
    assert all(len(value) <= 60 for value in shown) and len(set(shown)) == 5, shown
    assert any(value.endswith(" both sexes") for value in shown) and any(value.endswith(" men only") for value in shown)
    # a column of more values than one call lists, a column of too few values and a table of no numbers ask nothing
    many = [["Code", "Kind", "Rate"]] + [[f"c{at % (GROUP_VALUES_MOST + 1):03d}", "a", 1.5 + at] for at in range(3 * (GROUP_VALUES_MOST + 1))]
    assert group_records(_catalog(many)) == []
    assert group_records(_catalog([["Place", "Rate"]] + [[f"place {at % 2}", 2.5 + at] for at in range(12)])) == []
    assert group_records(_catalog([["Place", "Kind"]] + [[f"place {at % 4}", f"kind {at % 3}"] for at in range(24)])) == []

    def rule(name, question, state):
        if "values" not in state:
            return {}
        return {"group": 0.97} if state["values"][name] == "Total" else {"one": 0.97}
    _use_fake_reader()
    transport = FakeTransport(rule)
    prepared = _with_transport(transport, lambda: prepare(_workbook(rows)))
    assert prepared.groups == {"Orders": {4: {"Total": 0.97}}}, prepared.groups
    assert sum("values" in json.loads(body["input"][len("STATE:\n"):]) for body in transport.bodies) == 2, "one call a column"
    table = prepared.catalog.tables[0].table
    assert len(table.printed) == 12 and len(table.lines) == 60, "the fertility Totals printed; a birth rate's Total, alone in its group, a record"
    assert all(line.cells[3].value == "Total" and line.cells[2].value == "Fertility Rate" for line in table.printed)
    # contrastive: the API holds no value a group, and the workbook compiles as it did
    silent = FakeTransport(lambda *a: {})
    plain = _with_transport(silent, lambda: prepare(_workbook(rows)))
    assert plain.groups == {} and not plain.catalog.tables[0].table.printed and len(plain.catalog.tables[0].table.lines) == 72
    # a workbook with no such column asks no group call
    none = FakeTransport(lambda *a: {})
    _with_transport(none, lambda: prepare(_workbook([["Year", "Rate"]] + [[2000 + at, 2.5 + at] for at in range(12)])))
    assert not any("values" in json.loads(body["input"][len("STATE:\n"):]) for body in none.bodies)


BILLS = [["Bill", "Amount"], ["Rent", 1385.0], ["Power", 240.0], ["Water", 95.0], ["Food", 1050.0]]


def _beside(*names):
    """A rule that holds the lines of these names one more of the things their list names, and every other line the
    loading asks of for adding up others their total."""
    return lambda _key, question, _state: {} if set(question["criteria"]) != {"parts", "beside"} else {"beside" if question["instructions"].split('is named "')[1].split('"')[0] in names else "parts": 0.97}


def _tied_names(transport) -> list[list[str]]:
    """The lines asked of for adding up others, by their names, in each call of a loading that asks of any."""
    calls = [[question["instructions"] for question in body["questions"].values() if set(question["criteria"]) == {"parts", "beside"}] for body in transport.bodies]
    return [[asked.split('is named "')[1].split('"')[0] for asked in call] for call in calls if call]


def _lines_and_totals(prepared) -> dict[str, tuple[list[str], list[str]]]:
    """{tab: (the labels of its first table's lines, those of its printed totals)} of a workbook as loaded."""
    return {table.table.tab: ([line.label for line in table.table.lines], [line.label for line in table.table.printed]) for table in reversed(prepared.catalog.tables)}


def test_a_line_that_adds_up_others_is_asked_by_its_name_at_the_loading() -> None:
    """"Which bill is the largest" was answered Food: Rent, 1,385, is as much as the three other bills together, and was
    set apart as their total (made-up lists, 2026-12-25). What such a line is called tells, in any language, so the
    loading asks of each in one call, the line whose sum says the least first, and compiles the tab again with those
    held likelier one more of their list: Rent, a donor, a task, a student and 家賃 are lines again. Contrastive:
    "Gesamtsumme", "合計", "All fruit" and the regions under their places stay totals, and so does every line where the
    API holds neither the likelier. Negative: a line that names nothing and a total by the sheet's own formula are asked
    of by no call."""
    from engine.program.closed import TIED_FIRST, TIED_MOST, lines_of_the_list, tied_record
    def closed_by(name, *others):
        return [["Item", "Amount"], *([other, amount] for other, amount in zip(others, (240.0, 95.0, 1050.0))), [name, 1385.0]]
    kept = {"Bills": BILLS, "Donors": [["Donor", "Gift"], ["Ann Low", 200.0], ["Bo Ray", 150.0], ["Cy Fox", 150.0], ["Dee Pike", 500.0], ["Ed Lane", 75.0], ["Fay Moss", 40.0]],
            "Tasks": [["Task", "Hours"], ["Paint", 2.0], ["Sand", 3.0], ["Prime", 1.0], ["Hang", 6.0]],
            "Marks": [["Student", "Quiz", "Exam"], ["Ann", 10.0, 40.0], ["Bo", 15.0, 35.0], ["Cy", 25.0, 75.0], ["Di", 18.0, 61.0], ["Ed", 9.0, 52.0]], "家計": closed_by("家賃", "電気", "水道", "食費")}
    totals = {"Kosten": closed_by("Gesamtsumme", "Strom", "Wasser", "Essen"), "予算": closed_by("合計", "電気", "水道", "食費"), "Fruit": closed_by("All fruit", "Apples", "Pears", "Plums"),
              "Places": [["Place", "Visits"], ["Hull", 240.0], ["York", 95.0], ["Leeds", 1050.0], ["Yorkshire", 1385.0], ["Bath", 30.0], ["Wells", 45.0], ["Frome", 25.0], ["Somerset", 100.0]]}
    _bills, *more = [{"name": name, "rows": rows} for name, rows in {**kept, **totals}.items()]
    book = _workbook(BILLS, name="Bills", more=more)
    state, questions, keys = tied_record(table for tab in compile_workbook(book).tabs for table in tab.tables)
    order = ["Somerset", "Dee Pike", "Hang", "Rent", "家賃", "Gesamtsumme", "合計", "All fruit", "Yorkshire", "Cy"]
    assert [question["instructions"].split('"')[1] for question in questions.values()] == order and list(questions) == [f"n{at:02d}" for at in range(10)], [question["instructions"] for question in questions.values()]
    said = {name: question["instructions"] for name, question in zip(order, questions.values())}
    assert 'Its figure (1385 under "Amount") equals the sum of every other line of the list: "Power" (240); "Water" (95); "Food" (1050).' in said["Rent"], said["Rent"]
    assert 'Its figure (500 under "Gift") equals the sum of 3 lines of the list: "Ann Low" (200); "Bo Ray" (150); "Cy Fox" (150).' in said["Dee Pike"], said["Dee Pike"]
    assert state["lists"]["n03"] == {"sheet": "Bills", "title": "", "columns": ["Bill", "Amount"]} and keys["n03"] == ("Bills", (2, 1), frozenset({(2, 1), (2, 2)}), None), (state["lists"]["n03"], keys["n03"])
    fields = {"n03": {"beside": 0.51, "parts": 0.49}, "n01": {"beside": 0.5, "parts": 0.5}, "n05": {"parts": 0.97, "beside": 0.03}}
    assert lines_of_the_list(fields, keys) == {"Bills": {(2, 1), (2, 2)}}, "as likely a total, held a total, not answered"

    _use_fake_reader()
    transport = FakeTransport(_beside("Rent", "Dee Pike", "Hang", "Cy", "家賃"))
    held = _lines_and_totals(_with_transport(transport, lambda: prepare(book)))
    assert _tied_names(transport) == [order], _tied_names(transport)
    for name, rows in kept.items():
        assert held[name] == ([row[0] for row in rows[1:]], []), (name, held[name])
    for name, printed in (("Kosten", ["Gesamtsumme"]), ("予算", ["合計"]), ("Fruit", ["All fruit"]), ("Places", ["Yorkshire", "Somerset"])):
        assert held[name] == ([row[0] for row in totals[name][1:] if row[0] not in printed], printed), (name, held[name])
    silent = FakeTransport(lambda *a: {})
    held = _lines_and_totals(_with_transport(silent, lambda: prepare(_workbook(BILLS, name="Bills"))))
    assert held == {"Bills": (["Power", "Water", "Food"], ["Rent"])} and _tied_names(silent) == [["Rent"]], held

    unnamed, stated = closed_by(None, "Power", "Water", "Food"), {"name": "Stated", "rows": closed_by("Rent", "Power", "Water", "Food"), "formulas": [[4, 1, "=SUM(B2:B4)"]]}
    transport = FakeTransport(_beside("Rent"))
    held = _lines_and_totals(_with_transport(transport, lambda: prepare(_workbook(unnamed, name="Unnamed", more=[stated]))))
    assert _tied_names(transport) == [] and held == {"Unnamed": (["Power", "Water", "Food"], [""]), "Stated": (["Power", "Water", "Food"], ["Rent"])}, held
    # the call is held short: of a long list the first lines and the last three, of many lists TIED_MOST lines
    long = [["Item", "Amount"], *([f"Item {'abcdefghijkl'[at]}", 100.0 + 7 * at] for at in range(12)), ["All", 1662.0]]
    _state, questions, _keys = tied_record(compile_workbook(_workbook(long)).tabs[0].tables)
    assert [part.split('"')[1] if '"' in part else part for part in questions["n00"]["instructions"].split("of the list: ")[1].split(". Does")[0].split("; ")] == [
        *(f"Item {letter}" for letter in "abcdefghijkl"[:TIED_FIRST]), "… 3 more …", "Item j", "Item k", "Item l"], questions
    many = compile_workbook(_workbook(BILLS, name="Bills 0", more=[{"name": f"Bills {at}", "rows": BILLS} for at in range(1, TIED_MOST + 3)]))
    assert len(tied_record(tab.tables[0] for tab in many.tabs)[1]) == TIED_MOST, len(tied_record(tab.tables[0] for tab in many.tabs)[1])


def test_a_line_kept_in_its_list_leaves_others_to_be_asked_of() -> None:
    """Rent kept among the bills, the four may add up to a fifth, or to the sheet's own "Total", which stood among the
    bills while Rent was their total (made-up lists, 2026-12-25). The tab is compiled again and its new lines set apart
    are asked of in a call of their own, those asked of before aside, TIED_ROUNDS calls at most. Contrastive: a list
    whose line stays a total has nothing new to ask of. Negative: a line asked of and held a total is not asked again
    when another line of its tab is kept."""
    from engine.program.answer import TIED_ROUNDS
    _use_fake_reader()
    def loaded(rows, *beside):
        transport = FakeTransport(_beside(*beside))
        prepared = _with_transport(transport, lambda: prepare(_workbook(rows, name="Bills")))
        return _tied_names(transport), *_lines_and_totals(prepared)["Bills"]
    four = [["Bill", "Amount"], ["Power", 240.0], ["Water", 95.0], ["Food", 1050.0], ["Rent", 1385.0]]
    names = ["Power", "Water", "Food", "Rent"]
    assert loaded([*four, ["Car", 2770.0]], "Rent", "Car") == ([["Rent"], ["Car"]], [*names, "Car"], []), loaded([*four, ["Car", 2770.0]], "Rent", "Car")
    assert loaded([*four, ["Total", 2770.0]], "Rent") == ([["Rent"], ["Total"]], names, ["Total"]), loaded([*four, ["Total", 2770.0]], "Rent")
    assert loaded([*four, ["Car", 2770.0]]) == ([["Rent"]], ["Power", "Water", "Food", "Car"], ["Rent"]), loaded([*four, ["Car", 2770.0]])
    doubled = [["Bill", "Amount"], ["Power", 30.0], ["Water", 50.0], *([name, 80.0 * 2 ** at] for at, name in enumerate(("Food", "Rent", "Car", "Boat", "Tax")))]
    asked, lines, printed = loaded(doubled, "Food", "Rent", "Car", "Boat", "Tax")
    assert len(asked) == TIED_ROUNDS and len({name for call in asked for name in call}) == sum(map(len, asked)) and len(lines) + len(printed) == 7, (asked, lines, printed)
    headed = [["Item", "Amount"], ["Bills"], *four[1:], ["Fruit"], ["Apples", 31.0], ["Pears", 44.0], ["Plums", 27.0], ["All fruit", 102.0]]
    asked, _lines, printed = loaded(headed, "Rent")
    assert asked == [["All fruit", "Rent"]] and printed == ["All fruit"], (asked, printed)


def test_a_total_of_two_lines_is_asked_of_by_its_name_and_set_apart() -> None:
    """Two teams of two, each with its "Total" under it, came to 46 people for 23, and their average size was that of six (made-up
    lists, 2026-12-26). A line whose figures add up the few beside it stays in its list, for as few add up by chance as
    well, and what it is called tells: the loading asks of each by its name, "Total revenue" and "Total costs" of a
    statement too, and compiles again the tabs where one stands for the others. "Grand total" under two totals adds them up
    once those are known, and is asked of in the next call. A question of "the fruit items" is of the lines over "Fruit",
    which closes the list and was taken for the total of it all (compiler._own_block). "Whole load", "1115 kg" under "900 kg"
    and "215 kg", is asked of like any other: written with its unit it was a crate, and the crates weighed 2,230 kg.
    Contrastive: "Plums", as many as the apples and the pears over it, held one more of the list, stays a fruit, and
    "Clamps" of 1115 kg a crate, and so does every line where the API holds neither likelier; "Profit" beside the costs
    adds up nothing. Negative: a list with no such line, or of running numbers, asks nothing."""
    _use_fake_reader()
    def loaded(rows, *beside, rule=None):
        transport = FakeTransport(rule or _beside(*beside))
        prepared = _with_transport(transport, lambda: prepare(_workbook(rows, name="Sizes")))
        return _tied_names(transport), *_lines_and_totals(prepared)["Sizes"], prepared
    teams = [["Name", "Size"], ["Ann", 7.0], ["Bob", 4.0], ["Total", 11.0], ["Cy", 9.0], ["Dee", 3.0], ["Total", 12.0]]
    people = ["Ann", "Bob", "Cy", "Dee"]
    *held, prepared = loaded(teams)
    assert held == [[["Total", "Total"]], people, ["Total", "Total"]], held
    for aggregate, figure in (("sum", 23.0), ("avg", 5.75)):
        asked = _counting_rule({"form": "agg", "aggregate": aggregate, "measure": "Size", "answer_type": "number"})
        said = _with_transport(FakeTransport(asked), lambda asked=asked: answer(f"what is the {aggregate} of the sizes", _as_it_lies(prepared), RequestTables(prepared.catalog)))
        assert said.rows == ((figure,),), (aggregate, said.rows)
    *held, _prepared = loaded([*teams, ["Grand total", 23.0]])
    assert held == [[["Total", "Total"], ["Grand total"]], people, ["Total", "Total", "Grand total"]], held
    statement = [["Item", "2024"], ["Revenue"], ["Product", 12.0], ["Service", 6.0], ["Total revenue", 18.0], ["Costs"], ["Wages", 8.0], ["Rent", 2.0], ["Total costs", 10.0], ["Profit", 8.0]]
    *held, _prepared = loaded(statement)
    assert held == [[["Total costs", "Total revenue"]], ["Product", "Service", "Wages", "Rent", "Profit"], ["Total revenue", "Total costs"]], held
    goods = [["Item", "Cost"], ["Leeks", 12.0], ["Peas", 9.0], ["Vegetables", 21.0], ["Apples", 26.0], ["Pears", 24.0], ["Fruit", 50.0]]
    *held, prepared = loaded(goods)
    assert held == [[["Fruit", "Vegetables"]], ["Leeks", "Peas", "Apples", "Pears"], ["Vegetables", "Fruit"]], held
    for block, figure in (("fruit", 50.0), ("vegetables", 21.0)):
        asked = _counting_rule({"form": "agg", "aggregate": "sum", "measure": "Cost", "answer_type": "number", "section": block})
        said = _with_transport(FakeTransport(asked), lambda asked=asked, block=block: answer(f"what do the {block} items cost in all", _as_it_lies(prepared), RequestTables(prepared.catalog)))
        assert said.rows == ((figure,),), (block, said.rows, said.read_as)
    crates = [["Crate", "Weight"], ["Anvils", "900 kg"], ["Bolts", "215 kg"]]
    for last, beside, lines, totals, figure in (("Whole load", (), ["Anvils", "Bolts"], ["Whole load"], 1115.0), ("Clamps", ("Clamps",), ["Anvils", "Bolts", "Clamps"], [], 2230.0)):
        *held, prepared = loaded([*crates, [last, "1115 kg"]], *beside)
        assert held == [[[last]], lines, totals], held
        asked = _counting_rule({"form": "agg", "aggregate": "sum", "measure": "Weight", "answer_type": "number"})
        said = _with_transport(FakeTransport(asked), lambda asked=asked, prepared=prepared: answer("what do the crates weigh in all", _as_it_lies(prepared), RequestTables(prepared.catalog)))
        assert said.rows == ((figure,),), (last, said.rows, said.read_as)
    fruit = [["Fruit", "Count"], ["Apples", 3.0], ["Pears", 4.0], ["Plums", 7.0], ["Figs", 2.0]]
    names = [row[0] for row in fruit[1:]]
    for why, rule in (("one more of the list", _beside("Plums")), ("neither likelier", lambda _key, question, _state: {"parts": 0.5, "beside": 0.5} if "parts" in question["criteria"] else {}), ("not answered", lambda *a: {})):
        *held, _prepared = loaded(fruit, rule=rule)
        assert held == [[["Plums"]], names, []], (why, held)
    for rows in ([["Fruit", "Count"], ["Apples", 3.0], ["Pears", 4.0], ["Plums", 8.0]], [["No", "Name"], [1.0, "Ann"], [2.0, "Bob"], [3.0, "Cy"]]):
        *held, _prepared = loaded(rows)
        assert held[0] == [] and len(held[1]) == 3 and not held[2], (rows, held)


def test_a_figure_for_each_heading_is_of_its_lines_and_not_of_their_total() -> None:
    """"What is the average points of each team", over "Reds", Ann 7, Bob 4, "Total" 11 and the Blues' three lines, was 7.33 and 8:
    laid out with its headings a column before the names, the one form that groups by them, the sheet held each "Total" as
    one more player (made-up lists, 2026-12-26). The totals the loading set apart are totals of that layout too: 5.5 and
    6, two players each, 11 and 12 points. Contrastive: "Eve", as much as the two over her and held one more of the list,
    is a player of hers there as well. Negative: with no such line nothing is told and nothing changes."""
    _use_fake_reader()
    reds, blues = [["Reds"], ["Ann", 7.0], ["Bob", 4.0]], [["Blues"], ["Cy", 9.0], ["Dee", 3.0]]
    by_team = {"avg": "the average of Points for each Heading 1", "sum": "the total of Points for each Heading 1", "count": "the number of lines for each Heading 1"}

    def each_team(rows, *beside):
        """{aggregate: what the headings layout's list says of each team} of a sheet whose lines in ``beside`` the loading holds one more of the list."""
        prepared = _with_transport(FakeTransport(_headed("Reds", "Blues", more=_beside(*beside))), lambda: prepare(_workbook([["Name", "Points"], *rows], name="Teams")))
        assert list(prepared.arranged) == ["with headings"], list(prepared.arranged)
        out = {}
        for aggregate, line in by_team.items():
            reads = _counting_rule({"form": "breakdown", "aggregate": aggregate, "answer_type": "number", "key": "Heading 1", **({} if aggregate == "count" else {"measure": "Points"})})
            transport = FakeTransport(lambda name, asked, state, reads=reads: {NONE: 0.6} if name == "reading" else reads(name, asked, state))     # no reading decided: every layout is read
            _with_transport(transport, lambda aggregate=aggregate: answer(f"what is the {aggregate} of the points of each team", prepared, RequestTables(prepared.catalog)))
            out[aggregate] = {told.partition(" -> answer: ")[2] for _body, lines in _choice_bodies(transport) for told in lines if told.startswith(f'{line} on "Teams with headings" ->')}
        return out
    right = {"avg": {"Reds, 5.5 | Blues, 6.0"}, "sum": {"Reds, 11.0 | Blues, 12.0"}, "count": {"Reds, 2 | Blues, 2"}}
    assert each_team([*reds, ["Total", 11.0], *blues, ["Total", 12.0]]) == right, each_team([*reds, ["Total", 11.0], *blues, ["Total", 12.0]])
    three = each_team([*reds, ["Eve", 11.0], *blues], "Eve")
    assert three == {"avg": {"Reds, 7.33333333333333 | Blues, 6.0"}, "sum": {"Reds, 22.0 | Blues, 12.0"}, "count": {"Reds, 3 | Blues, 2"}}, three
    assert each_team([*reds, *blues]) == right, each_team([*reds, *blues])


def test_totals_that_make_up_the_whole_list_between_them_are_asked_of_by_no_call() -> None:
    """A manager's line over the people named under it was asked of by its name, which says nothing of a total, and read as
    one more of the list: the deals came to 6,070 in all, for 3,035 (a made-up sheet, 2026-12-26). Blocks that between
    them hold every line of a list, each line once, are summed by no accident where their totals say six powers of ten
    between them, so none of those is asked of, over its block or under it, whatever the API would hold of the name.
    Contrastive: a line as much as all the others ("Rent"), one as much as two of a longer list ("Cy"), the managers of a
    list where somebody stands under neither, and the one figure under them all are asked of as before. Negative: two
    donors, of 500 and 700, each as much as the three before them, share out their list by chance and are asked of."""
    _use_fake_reader()
    def loaded(rows, *totals):
        """(The names asked of in each call, the lines, the printed totals, what the lines' last figures come to), where every line asked of but ``totals`` is held one more of the list."""
        transport = FakeTransport(_beside(*(row[0] for row in rows if row[0] not in totals)))
        prepared = _with_transport(transport, lambda: prepare(_workbook(rows, name="Deals")))
        (lines, printed), table = _lines_and_totals(prepared)["Deals"], prepared.catalog.tables[0].table
        return _tied_names(transport), lines, printed, sum(line.cells[len(rows[0]) - 1].value for line in table.lines)
    people, managers = ["Ann Low", "Bo Ray", "Cy Fox", "Dee Pike"], ["Kim Shaw", "Lee Hart"]
    over = [["Rep", "Deals", "Value"], ["Kim Shaw", 27, 2113], ["Ann Low", 15, 1234], ["Bo Ray", 12, 879], ["Lee Hart", 31, 2422], ["Cy Fox", 18, 1457], ["Dee Pike", 13, 965]]
    under = [["Rep", "Value"], ["Ann Low", 1234], ["Bo Ray", 879], ["Kim Shaw", 2113], ["Cy Fox", 1457], ["Dee Pike", 965], ["Lee Hart", 2422]]
    for rows in (over, under):
        assert loaded(rows) == ([], people, managers, 4535), loaded(rows)
    assert loaded([*under, ["Everyone", 4535]], "Everyone") == ([["Everyone"]], people, [*managers, "Everyone"], 4535), loaded([*under, ["Everyone", 4535]], "Everyone")
    points = [["Student", "Points"], ["Ana", 1234], ["Bo", 879], ["Cy", 2113], ["Di", 1761], ["Ed", 952]]
    gifts = [["Donor", "Gift"], ["Ann Low", 120], ["Bo Ray", 230], ["Cy Fox", 150], ["Dee Pike", 500], ["Ed Lane", 310], ["Flo Moss", 240], ["Gus Hale", 150], ["Ida Wren", 700]]
    for rows, asked in ((BILLS, ["Rent"]), (points, ["Cy"]), ([*under, ["Flo Moss", 733]], managers), ([*over, ["Flo Moss", 6, 733]], managers), (gifts, ["Dee Pike", "Ida Wren"])):
        assert loaded(rows) == ([asked], [row[0] for row in rows[1:]], [], sum(row[-1] for row in rows[1:])), (asked, loaded(rows))


def test_a_line_the_sheet_holds_a_record_is_one_where_the_loading_lays_it_out_anew() -> None:
    """A case of 170 days is as much as the three lines over it once each of a case's officers has a line, 40, 40 and 90:
    laid out by its items, the sheet set it apart as their total (made-up rows, 2026-12-25). It is a record of the
    sheet, and the layouts are told so (Layout.kept), also where one is compiled again for a value that stands for the
    others, "Everyone" among the officers. No call asks of it. Contrastive: the lines of "Everyone" are printed there,
    as its reading says."""
    from engine.sheet.arranged import BY_ITEM, BY_PAIR
    cases = [["Case", "Officers", "Days"], ["Elm", "Ann, Bo", 40.0], ["Oak", "Ann", 90.0], ["Fir", "Cy", 170.0], ["Ash", "Di, Ann", 55.0], ["Yew", "Bo", 70.0], ["Box", "Ann, Cy", 30.0]]
    whole = [["Elm", "Everyone", 80.0], ["Box", "Everyone", 60.0], ["Yew", "Everyone", 75.0]]
    _use_fake_reader()
    for more, group in ((), None), (whole, "Everyone"):
        transport = FakeTransport(lambda key, _question, state: {"group": 0.97} if group and state.get("values", {}).get(key) == group else {})
        prepared = _with_transport(transport, lambda: prepare(_workbook([*cases, *more], name="Cases")))
        laid = {name: way.catalog.tables[0].table for name, way in prepared.arranged.items()}
        assert {BY_ITEM, BY_PAIR} <= set(laid) and _tied_names(transport) == [], (set(laid), _tied_names(transport))
        for way in (BY_ITEM, BY_PAIR):
            assert "Fir Cy" in [line.label for line in laid[way].lines] and [line.label for line in laid[way].printed] == [f"{case} {officer}" for case, officer, _days in more], (way, group)


CASH_FLOW = [["Cash flow", "2023"], ["Operating activities"], ["Net income", 500.0], ["Depreciation", 120.0], ["Change in receivables", -90.0], ["Investing activities"], ["Purchase of equipment", -400.0], ["Sale of land", 130.0]]


def _headed(*names, more=None):
    """A rule that holds the labels of these names headings of the lines under them and every other label alone on its
    line a line of the list; ``more`` answers the loading's other questions."""
    def rule(name, question, state):
        if set(question["criteria"]) != {"heading", "entry", "text"}:
            return more(name, question, state) if more else {}
        return {"heading" if question["instructions"].split('holds nothing but "')[1].split('". Is it')[0] in names else "entry": 0.97}
    return rule


def _labels_asked(transport) -> list[list[str]]:
    """The labels alone on their lines asked of, in each call of a loading that asks of any."""
    calls = [[question["instructions"] for question in body["questions"].values() if set(question["criteria"]) == {"heading", "entry", "text"}] for body in transport.bodies]
    return [[asked.split('holds nothing but "')[1].split('". Is it')[0] for asked in call] for call in calls if call]


def test_a_label_alone_on_its_line_is_asked_at_the_loading_whether_it_heads_the_lines_under_it() -> None:
    """"What did the investing activities come to?" was answered with the cash flow's whole sum, 260: "Investing
    activities", alone on its line over its figures, was one more line of the list, for a statement sent as plain text
    keeps no style that sets its headings apart (a made-up statement, 2026-12-25). What such a label says tells it from a
    line whose figure is missing, so the loading asks of all of them, of every tab, in one call that shows the lines
    around each, and compiles again the tabs with a likelier heading than not: -270, the activities' own sum, is read
    then. Contrastive: "Mia Roe" without a score and "prices include VAT", held no heading, stay lines as they were, and so
    does every label where the API holds none likelier. Negative: a workbook without such a label, or a tab with more than
    HEADINGS_MOST of them, a list of names with a figure here and there, asks nothing."""
    from engine.program.closed import HEADINGS_MOST, heading_record, headings_read
    costs = [["Item", "Cost"], ["Marketing"], ["Posters", 120.0], ["Radio", 340.0], ["Flyers", 75.0], ["Office"], ["Paper", 60.0], ["Pens", 25.0], ["Travel"], ["Trains", 410.0], ["Hotels", 520.0]]
    shop = [["品名", "値段"], ["飲み物"], ["お茶", 150.0], ["コーヒー", 380.0], ["ジュース", 210.0], ["お菓子"], ["せんべい", 260.0], ["ようかん", 540.0]]
    scores = [["Name", "Score"], ["Ann Lee", 71.0], ["Bo Day", 64.0], ["Gus Low", 77.0], ["Mia Roe"], ["Cy Fox", 83.0], ["Di Orr", 58.0], ["Eve Ash", 90.0], ["Hal Fir", 69.0], ["Ida Yew", 95.0], ["Jo Hay", 52.0]]
    prices = [["Item", "Price"], ["Pen", 2.5], ["prices include VAT"], ["Ink", 8.0], ["Cap", 4.75], ["Pad", 3.2]]
    tabs = {"Cash": CASH_FLOW, "Costs": costs, "店": shop, "Scores": scores, "Prices": prices}
    book = _workbook(CASH_FLOW, name="Cash", more=[{"name": name, "rows": rows} for name, rows in tabs.items() if name != "Cash"])
    headings = ["Operating activities", "Investing activities", "Marketing", "Office", "Travel", "飲み物", "お菓子"]
    state, questions, keys = heading_record(compile_workbook(book).tabs)
    assert keys == {f"u{at:02d}": (*of, False) for at, of in enumerate([("Cash", (2, 1)), ("Cash", (6, 1)), ("Costs", (2, 1)), ("Costs", (6, 1)), ("Costs", (9, 1)), ("店", (2, 1)), ("店", (6, 1)), ("Scores", (5, 1)), ("Prices", (3, 1))])}, keys
    assert questions["u01"]["instructions"].startswith('On the sheet "Cash", line 6 holds nothing but "Investing activities". Is it a heading') and set(questions["u01"]["criteria"]) == {"heading", "entry", "text"}, questions["u01"]
    assert state["sheets"]["Scores"] == {"line 3": "Bo Day | 64.0", "line 4": "Gus Low | 77.0", "line 5": "Mia Roe", "line 6": "Cy Fox | 83.0", "line 7": "Di Orr | 58.0", "line 8": "Eve Ash | 90.0", "line 9": "Hal Fir | 69.0",
                                         "line 10": "Ida Yew | 95.0"}, "the lines around it alone"
    fields = {"u00": {"heading": 0.51, "entry": 0.49}, "u01": {"heading": 0.5, "entry": 0.5}, "u02": {"heading": 0.9, "entry": 0.1}, "u05": {"text": 0.97, "heading": 0.03}}
    assert headings_read(fields, keys) == ({"Cash": {(2, 1)}, "Costs": {(2, 1)}}, {}), "as likely a line, words of another kind, not answered"

    _use_fake_reader()
    def sections(prepared):
        return {table.table.tab: [(*line.section, line.label) for line in table.table.lines] for table in prepared.catalog.tables}
    def listed(rows):
        return [(row[0],) for row in rows[1:]]
    transport = FakeTransport(_headed(*headings))
    held = sections(_with_transport(transport, lambda: prepare(book)))
    assert _labels_asked(transport) == [[*headings, "Mia Roe", "prices include VAT"]], _labels_asked(transport)
    assert held["Cash"] == [*(("Operating activities", name) for name in ("Net income", "Depreciation", "Change in receivables")), *(("Investing activities", name) for name in ("Purchase of equipment", "Sale of land"))], held["Cash"]
    assert [section for section, _name in held["Costs"]] == ["Marketing"] * 3 + ["Office"] * 2 + ["Travel"] * 2 and [section for section, _name in held["店"]] == ["飲み物"] * 3 + ["お菓子"] * 2, held
    assert held["Scores"] == listed(scores) and held["Prices"] == listed(prices), held
    silent = FakeTransport(lambda *a: {})
    held = sections(_with_transport(silent, lambda: prepare(book)))
    assert held == {name: listed(rows) for name, rows in tabs.items()} and len(_labels_asked(silent)) == 1, held

    # what the lines under a heading come to is among the readings of the question
    asked = _counting_rule({"form": "agg", "aggregate": "sum", "measure": "2023", "answer_type": "number", "section": "investing activities"})
    under = 'the total of 2023 on "Cash" where under "investing activities"'
    for names, figure in ((headings, ((-270.0,),)), ((), None)):
        prepared = _as_it_lies(_with_transport(FakeTransport(_headed(*names)), lambda: prepare(_workbook(CASH_FLOW, name="Cash"))))
        said = _with_transport(FakeTransport(asked), lambda: answer("what did the investing activities come to", prepared, RequestTables(prepared.catalog)))
        assert dict(zip(_late_lines(said), _late_rows(said))).get(under) == figure and (said.rows == ((-270.0,),)) is bool(names), (names, said.rows)

    # the tab compiled again holds them beside what else the loading read of it: the days written with a month's word
    plan = [["Task", "Due", "Cost"], ["Marketing"], ["Posters", "Mar 5 2024", 120.0], ["Radio", "Mar 9 2024", 340.0], ["Office"], ["Paper", "Mar 12 2024", 60.0], ["Pens", "Mar 30 2024", 25.0]]
    dated = _headed("Marketing", "Office", more=lambda _name, question, _state: {"date": 0.95} if "date" in question["criteria"] else {"o03": 0.9} if '"Mar"' in question["instructions"] else {})
    table = _with_transport(FakeTransport(dated), lambda: prepare(_workbook(plan, name="Plan"))).catalog.tables[0]
    assert [line.section for line in table.table.lines] == [("Marketing",)] * 2 + [("Office",)] * 2 and table.days[1] == ["2024-03-05", "2024-03-09", "2024-03-12", "2024-03-30"], (table.table.lines, table.days[1])

    full = FakeTransport(_headed())
    _with_transport(full, lambda: prepare(_workbook([row for row in costs if len(row) > 1], name="Costs")))
    assert _labels_asked(full) == [], _labels_asked(full)
    for count in (HEADINGS_MOST, HEADINGS_MOST + 1):
        names = _workbook([["Name", "Score"], *(row for at in range(count) for row in ([f"Player {at}"], [f"Substitute {at}", at + 0.5]))], name="Names")
        assert len(heading_record(compile_workbook(names).tabs)[1]) == (count if count == HEADINGS_MOST else 0), count


def test_a_name_alone_under_a_list_is_asked_of_and_every_label_once_the_lists_totals_are_known() -> None:
    """"Eve", new and with no score yet, was a note under the list, and "how many people are listed" 4 for 5, very likely
    correct (a made-up list, 2026-12-26). A text alone right under a table, in the column that names its lines and no longer
    than the longest of their names, is asked of with the labels that may be headings, and is one more line of the list where the
    API reads it so. The labels are asked of after the lines that add up others: "Melon", 100 under the three fruits that
    cost as much together, was held for their total while they were, so "Dairy" after it was asked of as no label at all
    and the fruit came to 500, the whole list's. Contrastive: read as a heading or as words of another kind, or not
    answered, the name stays a note. Negative: a longer text, one after a blank line or in another column, and what stands
    under any of those, are asked of by nothing."""
    _use_fake_reader()
    people = [["Name", "Size", "Score"], ["Ann", 3.0, 7.0], ["Bob", 1.0, 4.0], ["Cyril", 2.0, 9.0], ["Di", 5.0, 2.0]]
    names = ["Ann", "Bob", "Cyril", "Di"]
    def loaded(rows, rule):
        transport = FakeTransport(rule)
        prepared = _with_transport(transport, lambda: prepare(_workbook(rows, name="People")))
        return _labels_asked(transport), _lines_and_totals(prepared)["People"][0], prepared
    said = lambda what: lambda _name, question, _state: {what: 0.97} if what in question["criteria"] else {}     # noqa: E731
    asked, lines, prepared = loaded([*people, ["Eve"], ["Alexa"]], _headed())
    assert (asked, lines) == ([["Eve", "Alexa"]], [*names, "Eve", "Alexa"]), (asked, lines)
    counted = _with_transport(FakeTransport(_counting_rule({"form": "agg", "aggregate": "count"})), lambda: answer("how many people are listed", _as_it_lies(prepared), RequestTables(prepared.catalog)))
    assert counted.rows == ((6,),), counted.rows
    for rule in (said("heading"), said("text"), lambda *a: {}):
        assert loaded([*people, ["Eve"]], rule)[:2] == ([["Eve"]], names), loaded([*people, ["Eve"]], rule)[:2]
    for why, under in (("longer than every name", [["as of May"], ["Eve"]]), ("after a blank line", [[], ["Eve"]]), ("in another column", [[None, "Eve"]])):
        assert loaded([*people, *under], _headed())[:2] == ([], names), (why, loaded([*people, *under], _headed())[:2])

    goods = [["Item", "Cost"], ["Fruit"], ["Apples", 31.0], ["Pears", 42.0], ["Plums", 27.0], ["Melon", 100.0], ["Dairy"], ["Milk", 210.0], ["Cheese", 90.0]]
    for kept, labels, fruit in ((("Melon",), [["Fruit", "Dairy"]], ["Apples", "Pears", "Plums", "Melon"]), ((), [], ["Apples", "Pears", "Plums"])):     # over a total of its own, a label is a heading unasked
        transport = FakeTransport(_headed("Fruit", "Dairy", more=_beside(*kept)))
        table = _with_transport(transport, lambda: prepare(_workbook(goods, name="Goods"))).catalog.tables[0].table
        assert _tied_names(transport) == [["Melon"]] and _labels_asked(transport) == labels, (_tied_names(transport), _labels_asked(transport))
        assert [line.label for line in table.lines if line.section[:1] == ("Fruit",)] == fruit and [line.label for line in table.lines if line.section == ("Dairy",)] == ["Milk", "Cheese"], [(line.label, line.section) for line in table.lines]


def test_a_column_written_in_parts_is_asked_of_at_the_loading() -> None:
    """Medalists written a name to a line of the cell, each once, were one name of two ("Ann Lee Bo Day"), and "how many
    bronze medals were handed out" counted 13 cells for 22 players (WikiTableQuestions csv/204-csv/765.csv, 2026-12-25).
    Nothing in the cells tells them from "Elm, Ohio", so the loading asks of each such column whether its parts are things
    of one kind or facts of one thing, LISTING_COLUMNS columns a call, and compiles the tab again where it reads a list at
    LISTING_FLOOR. Contrastive: a column whose cells show it themselves, and one in no parts, are not asked of; an answer
    under the floor leaves the sheet as it was. Skills typed "Python, SQL and Excel", "Excel and Word" and "Python & R" are
    asked of by the comma, the word and the sign in one question, and read by all three (made-up sheet of the review,
    2026-12-26); departments with "and" in their names are not asked of."""
    from engine.program.closed import LISTING_COLUMNS, LISTING_FLOOR, listing_marks, listing_records
    from engine.sheet.lists import ListForm
    rows = [["Games", "Bronze", "Venue", "Umpires"], ["g1", "Ann Lee\nBo Day", "Elm, Ohio", "Jo, Kay"], ["g2", "Cy Fox\nDi Orr", "Oak, Iowa", "Kay"], ["g3", "Eve Ash\nFay Elm", "Fir, Utah", "Max, Jo"],
            ["g4", "Gil Oak\nHal Fir", "Ash, Ohio", "Kay, Max"], ["g5", "Kay Rye", "Yew, Iowa", "Jo"]]
    [(state, questions, keys)] = listing_records(_catalog(rows))
    assert keys == {"c00": [("Orders", 2, "\n")], "c01": [("Orders", 3, ",")]}, "the umpires come back and change places: a list as they stand"
    assert state == {"columns": {"c00": {"header": "Bronze", "cells": [row[1] for row in rows[1:5]]}, "c01": {"header": "Venue", "cells": ["Elm, Ohio", "Oak, Iowa", "Fir, Utah", "Ash, Ohio"]}}}
    assert "set apart by a line break" in questions["c00"]["instructions"] and "set apart by a comma" in questions["c01"]["instructions"] and set(questions["c00"]["criteria"]) == {"list", "one"}
    assert listing_marks({"c00": {"list": LISTING_FLOOR, "one": 1 - LISTING_FLOOR}, "c01": {"list": LISTING_FLOOR - 0.01, "one": 0.11}}, keys) == [("Orders", 2, "\n")]
    wide = [["Games"] + [f"Pair {at}" for at in range(LISTING_COLUMNS + 2)]] + [[f"g{row}"] + [f"P{row}a{at} Lee\nP{row}b{at} Day" for at in range(LISTING_COLUMNS + 2)] for row in range(5)]
    assert [len(questions) for _state, questions, _keys in listing_records(_catalog(wide))] == [LISTING_COLUMNS, 2]

    def rule(name, question, state):
        if set(question["criteria"]) != {"list", "one"}:
            return {}
        return {"list": 0.97} if state["columns"][name]["header"] == "Bronze" else {"one": 0.97}
    _use_fake_reader()
    transport = FakeTransport(rule)
    asked = lambda sent: sum(set(body["questions"].get("c00", {}).get("criteria", ())) == {"list", "one"} for body in sent.bodies)     # noqa: E731
    prepared = _with_transport(transport, lambda: prepare(_workbook(rows)))
    table = prepared.catalog.tables[0]
    assert table.list_columns == (1, 3) and table.list_forms[1] == ListForm(";", breaks=True) and table.texts[1][0] == "Ann Lee; Bo Day" and table.texts[2][0] == "Elm, Ohio", table.list_forms
    assert table.items(1)[0] == ("Ann Lee", "Bo Day") and asked(transport) == 1
    assert {tab.table.tab for tab in prepared.arranged["by item"].catalog.tables} == {"Orders by item of Bronze", "Orders by item of Umpires"}
    unread = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(rows)))
    assert unread.catalog.tables[0].list_columns == (3,) and unread.catalog.tables[0].texts[1][0] == "Ann Lee Bo Day", unread.catalog.tables[0].texts[1][0]
    none = FakeTransport(lambda *a: {})
    _with_transport(none, lambda: prepare(_workbook([row[:1] + row[3:] for row in rows])))
    assert not asked(none)
    typed = [["Name", "Skills", "Department"], ["Ann", "Python, SQL and Excel", "Research and Development"], ["Ben", "Excel and Word", "Health, Safety and Environment"], ["Cy", "Python & R", "Sales and Marketing"],
             ["Di", "SQL, Python, Tableau", "Legal, Risk and Compliance"]]
    [(state, questions, keys)] = listing_records(_catalog(typed))
    assert keys == {"c00": [("Orders", 2, ", and &")]} and state == {"columns": {"c00": {"header": "Skills", "cells": [row[1] for row in typed[1:]]}}}, (keys, state)
    assert 'set apart by a comma or "and" or "&"' in questions["c00"]["instructions"], questions
    transport = FakeTransport(lambda name, question, state: {"list": 0.97} if set(question["criteria"]) == {"list", "one"} else {})
    table = _with_transport(transport, lambda: prepare(_workbook(typed))).catalog.tables[0]
    assert table.list_columns == (1,) and list(table.items(1)) == [("Python", "SQL", "Excel"), ("Excel", "Word"), ("Python", "R"), ("SQL", "Python", "Tableau")] and asked(transport) == 1, table.items(1)


def test_the_texts_that_say_a_line_has_none_are_asked_of_once_at_the_loading() -> None:
    """A sheet writes "None" where a season had no cable network and "N/A" where a contact has no phone, and each was
    read as a name: "how many different cable networks" counted it, "both a cable network and a radio station" kept it
    (the generated sweep, 2026-12-25). The loading asks of each text column which of its texts say there is none, one
    question a header over every tab that has it; the tables hold those a column writes (CatalogTable.none_texts), the
    sheet laid out anew too. Contrastive: "NA" that names a territory is that column's own text, no other column's.
    Negative: a rest taken together ("other"), a total or a note has an option of its own and is no such text; a column
    of fewer than three texts, of numbers or of dates, a text with a digit in it and a sentence are not asked of."""
    from engine.program.closed import NONE_REST, NONE_SHARE, none_record, none_texts
    held = [["Season", "Cable network", "Radio station", "Kind", "Home", "Notes", "Games"],
            ["1990", "None", "KZAP", "Weekend", "yes", "the first season on the air, with three announcers", 12],
            ["1991", "SportsNet", "KFBK", "other", "no", "n/a", 30], ["1992", "SportsNet", "None", "Daily", "yes", "moved to a Sunday slot", 41],
            ["1993", "MetroTV", "KZAP", "Weekend", "no", "ran on two stations", 18], ["1994", "None", "KFBK", "other", "yes", "KZAP 2", 25]]
    more = {"name": "Radio", "rows": [["Station", "Radio station", "Territory"], ["a", "unknown", "NA"], ["b", "KZAP", "EMEA"], ["c", "KFBK", "APAC"], ["d", "KXRQ", "NA"]]}
    catalog = _catalog(held, more=[more])
    state, questions, keys = none_record(catalog)
    asked = {header: texts for header, texts in keys.values()}
    assert state == {} and list(asked) == ["cable network", "radio station", "kind", "notes", "station", "territory"], asked
    assert set(asked["radio station"]) == {"kzap", "kfbk", "none", "unknown", "kxrq"}, "one question a header, over both tabs"
    assert set(asked["notes"]) == {"n/a", "moved to a sunday slot", "ran on two stations"}, "no sentence and no text with a digit in it"
    question = questions[next(key for key, (header, _texts) in keys.items() if header == "cable network")]
    assert '"Cable network"' in question["instructions"] and '"None"' in question["criteria"].values() and {NONE, NONE_REST} < set(question["criteria"])
    of = {header: key for key, (header, _texts) in keys.items()}
    option = lambda header, text: f"v{asked[header].index(text):02d}"     # noqa: E731
    fields = {of["cable network"]: {option("cable network", "none"): 0.97}, of["radio station"]: {option("radio station", "none"): 0.5, option("radio station", "unknown"): 0.4},
              of["kind"]: {option("kind", "other"): NONE_SHARE + 0.1, NONE_REST: 0.6}, of["territory"]: {option("territory", "na"): 0.2, NONE: 0.8}}
    assert none_texts(fields, keys) == {"cable network": ("none",), "radio station": tuple(text for text in asked["radio station"] if text in ("none", "unknown"))}

    def rule(name, question, state):
        if NONE_REST not in question["criteria"]:
            return {}
        said = [option for option, text in question["criteria"].items() if text in ('"None"', '"unknown"', '"n/a"')]
        return {option: 0.9 / len(said) for option in said} if said else {NONE: 0.95}
    _use_fake_reader()
    transport = FakeTransport(rule)
    prepared = _with_transport(transport, lambda: prepare(_workbook(held, name="Games", more=[more])))
    games, radio = prepared.catalog.tables[:2]
    assert games.none_texts == {1: ("none",), 2: ("none",), 5: ("n/a",)} and radio.none_texts == {1: ("unknown",)}, (games.none_texts, radio.none_texts)
    assert sum(any(NONE_REST in question["criteria"] for question in body["questions"].values()) for body in transport.bodies) == 1, "asked once a workbook"
    plain = FakeTransport(lambda *a: {})
    prepared = _with_transport(plain, lambda: prepare(_workbook([["Item", "Paid"], ["1", "yes"], ["2", "no"], ["3", "yes"]])))
    assert not prepared.catalog.tables[0].none_texts and not any(NONE_REST in question["criteria"] for body in plain.bodies for question in body["questions"].values())


PLAYERS = [["Player", "Value", "Height", "Best round", "Won"], ["Ann", "€110.5M", "1.88m", "4R", 12.0], ["Bo", "€2M", "1.75m", "1R", 3.0], ["Cy", "€900K", "1.69m", "2R", 4.0], ["Di", "€77M", "1.93m", "3R", 9.0], ["Ed", "€640K", "1.71m", "2R", 5.0]]


def test_the_letters_after_a_columns_numbers_are_asked_of_at_the_loading() -> None:
    """"Who is the least valuable player?" over "€110.5M", "€2M" and "€640K" had no number to rank by (2026-12-25, made-up
    rows). "M" is a million under "Value" and "m" is metres under "Height", and "2R" is a round: the loading asks of each
    different letters what they say, SUFFIX_COLUMNS columns a call, and compiles the tab again with those read at
    SUFFIX_FLOOR as a magnitude or a unit. Contrastive: letters read as neither leave their column as it was, as an answer
    under the floor does. One word apart after every number is asked of too: "$1.2 million" is a magnitude, and "20 tons",
    held a unit or not answered, reads as before; "$500 thousand" beside "$1.2 million" is in full, or a text where nothing
    says what the two words are. Negative: a workbook whose numbers have no letters asks nothing."""
    from engine.program.closed import SUFFIX_COLUMNS, SUFFIX_FLOOR, suffix_powers, suffix_records
    [(state, questions, keys)] = suffix_records(_catalog(PLAYERS))
    assert keys == {"c00_0": ("M", [("Orders", 2)]), "c00_1": ("K", [("Orders", 2)]), "c01_0": ("m", [("Orders", 3)]), "c02_0": ("R", [("Orders", 4)])}, keys
    assert state == {"columns": {"c00": {"header": "Value", "cells": ["€110.5M", "€2M", "€77M", "€900K", "€640K"]}, "c01": {"header": "Height", "cells": [row[2] for row in PLAYERS[1:5]]},
                                 "c02": {"header": "Best round", "cells": ["4R", "1R", "2R", "3R"]}}}, state
    assert 'What does "K" say of the number before it?' in questions["c00_1"]["instructions"] and {"g03", "g06", "g07", "unit", NONE} <= set(questions["c00_1"]["criteria"])
    assert suffix_powers({"c00_0": {"g06": SUFFIX_FLOOR}, "c00_1": {"g03": SUFFIX_FLOOR - 0.01}, "c01_0": {"unit": 0.9}, "c02_0": {NONE: 0.9}}, keys) == [("Orders", 2, "M", 6), ("Orders", 3, "m", 0)]
    wide = [["Player"] + [f"Fee {at}" for at in range(SUFFIX_COLUMNS + 2)]] + [[f"p{row}"] + [f"{row + 1}.5M" for _at in range(SUFFIX_COLUMNS + 2)] for row in range(4)]
    assert [len(asked) for _state, asked, _keys in suffix_records(_catalog(wide))] == [SUFFIX_COLUMNS, 2]

    def rule(name, question, state):
        if "g07" not in question["criteria"]:
            return {}
        return {{"c00_0": "g06", "c00_1": "g03", "c01_0": "unit", "c02_0": NONE}[name]: 0.97}
    _use_fake_reader()
    transport = FakeTransport(rule)
    table = _with_transport(transport, lambda: prepare(_workbook(PLAYERS))).catalog.tables[0]
    assert [column.kind for column in table.columns[:5]] == ["text", "number", "number", "text", "number"], table.columns
    assert table.numbers[1] == [110_500_000.0, 2_000_000.0, 900_000.0, 77_000_000.0, 640_000.0] and table.numbers[2][0] == 1.88 and table.texts[1][2] == "€900K", (table.numbers[1], table.texts[1])
    assert sum("c00_0" in body["questions"] for body in transport.bodies) == 1
    unread = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(PLAYERS))).catalog.tables[0]
    assert [column.kind for column in unread.columns[:5]] == ["text", "text", "text", "text", "number"], unread.columns
    boats, raised = ([["Boat", "Load"], *([name, f"{number} {word}"] for name, number in (("Ann", "1,370"), ("Bo", "20"), ("Cy", "35"), ("Di", "4.5")))] for word in ("tons", "million"))
    for rows, said, first, unit in ((boats, "unit", 1370.0, "tons"), (boats, None, 1370.0, "tons"), (raised, "g06", 1_370_000_000.0, "")):
        asked = FakeTransport(lambda _name, question, _state, said=said: {said: 0.97} if said and "g07" in question["criteria"] else {})
        table = _with_transport(asked, lambda rows=rows: prepare(_workbook(rows))).catalog.tables[0]
        assert (table.columns[1].kind, table.columns[1].unit, table.numbers[1][0], table.texts[1][3]) == ("number", unit, first, rows[4][1]), (said, table.columns[1], table.numbers[1])
        assert sum("c00_0" in body["questions"] for body in asked.bodies) == 1
    apart = [["Startup", "Raised"], ["Alba", "$1.2 million"], ["Birch", "$500 thousand"], ["Cove", "$3 million"], ["Dune", "$2.25 million"]]
    for powers, kind, numbers in (({"million": "g06", "thousand": "g03"}, "number", [1_200_000.0, 500_000.0, 3_000_000.0, 2_250_000.0]), ({"million": "g06"}, "text", [None] * 4), ({}, "text", [None] * 4)):
        says = FakeTransport(lambda _name, question, _state, powers=powers: {power: 0.97 for word, power in powers.items() if "g07" in question["criteria"] and f'"{word}"' in question["instructions"]})
        table = _with_transport(says, lambda: prepare(_workbook(apart))).catalog.tables[0]
        assert (table.columns[1].kind, table.numbers[1]) == (kind, numbers), (powers, table.columns[1], table.numbers[1])
    none = FakeTransport(lambda *a: {})
    _with_transport(none, lambda: prepare(_workbook([["Boat", "Load"], ["Ann", "1,370"], ["Bo", 20.0], ["Cy", 35.0], ["Di", 4.0]])))
    assert not any("c00_0" in body["questions"] for body in none.bodies)


INVOICED = [["Item", "Paid", "Room", "Load", "Code", "Fragt", "Fee"], ["Desk", "Rs. 1,23,456", "Room 12", "€1.5K", "C4101", "kr. 1.234,50", "₹2,50,463"], ["Lamp", "Rs. 45,000", "Room 14", "€640K", "C4102", "kr. 850,00", "₹900"],
            ["Sofa", "Rs. 7,500", "Room 3", "€2K", "C4107", "kr. 12,25", "₹1,200"], ["Rug", "Rs. 9,12,000", "Room 21", "€77K", "C4110", "kr. 99,75", "₹75"]]


def test_the_letters_before_a_columns_numbers_are_asked_of_once_in_words_of_their_own() -> None:
    """Amounts written "Rs. 1,23,456" or "kr. 1.234,50" were text to every question (made-up invoices, 2026-12-26). The
    loading asks what the letters before a column's numbers say as it asks of those after them, of the number that
    follows: a currency's are its unit, and those of "Room 12" are part of a name. A column is asked of once, whichever
    of the workbook's tabs hold it again. Contrastive: letters after the numbers ("€1.5K") are asked of as before, and a
    column whose letters are read as neither, or below the floor, stays text. Negative: a code ("C4101") and an amount
    under its currency's own sign ask nothing, and a repair list's days, plain numbers, neither."""
    import re

    from engine.program.closed import PREFIX_QUESTION, SUFFIX_FLOOR, SUFFIX_QUESTION, suffix_records
    repairs = {"name": "Repairs", "rows": [["Part", "Paid", "Days"], *([part, row[1], days] for part, row, days in zip(("Leg", "Bulb", "Seat", "Fringe"), INVOICED[1:], (3, 5, 12, 8)))]}
    [(state, questions, keys)] = suffix_records(_catalog(INVOICED, more=[repairs]))
    assert keys == {"c00_0": ("Rs.", [("Orders", 2), ("Repairs", 2)]), "c01_0": ("Room", [("Orders", 3)]), "c02_0": ("K", [("Orders", 4)]), "c03_0": ("kr.", [("Orders", 6)])}, keys
    assert {name: held["header"] for name, held in state["columns"].items()} == {"c00": "Paid", "c01": "Room", "c02": "Load", "c03": "Fragt"} and state["columns"]["c00"]["cells"] == [row[1] for row in INVOICED[1:]], state
    asked = {name: question["instructions"] for name, question in questions.items()}
    assert asked == {name: (SUFFIX_QUESTION if letters == "K" else PREFIX_QUESTION).format(key=name[:3], suffix=letters) for name, (letters, _columns) in keys.items()}, asked
    assert 'What does "Rs." say of the number after it?' in asked["c00_0"] and 'What does "K" say of the number before it?' in asked["c02_0"] and all({"g03", "unit", NONE} <= set(question["criteria"]) for question in questions.values())
    # a negative amount first: its letters stand before the number still
    owed = [["Item", "Owed"], ["a", "-USD 5.50"], ["b", "USD 12.25"], ["c", "(USD 40.00)"], ["d", "USD 7.80"]]
    [(_state, questions, keys)] = suffix_records(_catalog(owed))
    assert keys == {"c00_0": ("USD", [("Orders", 2)])} and "stands before" in questions["c00_0"]["instructions"], (keys, questions)

    def loaded(says):
        def rule(name, question, state):
            letters = re.search(r'write numbers, and "([^"]+)" stands', question["instructions"])
            return {option: share for option, share in says[letters[1]].items()} if letters else {}
        transport = FakeTransport(rule)
        _use_fake_reader()
        table = _with_transport(transport, lambda: prepare(_workbook(INVOICED, more=[repairs]))).catalog.tables[0]
        return transport, [(column.name, column.kind, column.unit) for column in table.columns[1:6]], table
    transport, columns, table = loaded({"Rs.": {"unit": 0.95}, "Room": {NONE: 0.98}, "K": {"g03": 0.97}, "kr.": {"unit": 0.96}})
    assert columns == [("Paid", "number", "rs"), ("Room", "text", ""), ("Load", "number", ""), ("Code", "text", ""), ("Fragt", "number", "kr")], columns
    assert (table.numbers[1], table.numbers[3], table.numbers[5]) == ([123456.0, 45000.0, 7500.0, 912000.0], [1500.0, 640000.0, 2000.0, 77000.0], [1234.5, 850.0, 12.25, 99.75]), table.numbers
    assert sum("c00_0" in body["questions"] and "Rs." in body["questions"]["c00_0"]["instructions"] for body in transport.bodies) == 1, "one call, one question for the two tabs' column"
    _sent, columns, _table = loaded({"Rs.": {"unit": SUFFIX_FLOOR - 0.01}, "Room": {NONE: 0.98}, "K": {"g03": 0.97}, "kr.": {NONE: 0.9}})
    assert [kind for _name, kind, _unit in columns] == ["text", "text", "number", "text", "text"], columns


OFFICERS = [["Case", "Officers", "Days"], ["c1", "Ann Lee, Bo Day", 4.0], ["c2", "Ann Lee", 9.0], ["c3", "Cy Fox, Ann Lee", 2.0], ["c4", "Di Orr", 5.0], ["c5", "Bo Day", 7.0], ["c6", "Ann Lee, Cy Fox", 3.0]]


def _asked_of_items(question, way, wanted, own, laid, rows=OFFICERS):
    """(the answer, the transport) of ``question`` where the lists call reads it as about the items by ``way``, the
    reading call as ``wanted`` says, and the choice gives the line of the sheet's own layout that holds own[0] own[1] and
    the line of the laid out one that holds laid[0] laid[1], each the first line where none holds it."""
    def rule(name, asked, state):
        if name == "items":
            return {way: 0.9}
        if name == "reading":
            texts = {option: text for option, text in asked["criteria"].items() if option != NONE}
            line, share = laid if any(" by item of " in text or " by pair of " in text for text in texts.values()) else own
            return {next((option for option, text in texts.items() if line in text), next(iter(texts))): share}
        option = _option(asked, wanted[name]) if name in wanted else None
        return {option: 0.8, NONE: 0.15} if option is not None and NONE in asked["criteria"] else {option: 0.9} if option is not None else {NONE: 0.9} if NONE in asked["criteria"] else {}
    _use_fake_reader()
    prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(rows, name="Cases")))
    transport = FakeTransport(rule)
    return _with_transport(transport, lambda: answer(question, prepared, RequestTables(prepared.catalog))), transport


def test_a_question_about_the_items_of_a_cell_is_asked_of_the_sheet_laid_out_by_them() -> None:
    """"Who has worked with Ann Lee?" was served the cells that name her, at likely correct, and the days of each officer
    those of each combination (the generated sweep, 2026-12-25): a cell of several names is one value to the sheet's own
    layout. Where the lists call reads a question as about the items of such a column, the sheet laid out by them is asked
    too: of who stands beside whom its decided answer is served, of an item's figures the likelier of the two. Contrastive:
    a question read as about the rows is asked of the sheet's own layout alone where that is decided. Negative: a workbook
    with no such column is sent no lists call."""
    show = {"form": "show", "shown": "Other Officers", "value": "'Ann Lee'", "filter": "Officers"}
    beside, transport = _asked_of_items("who has worked with Ann Lee?", "ib", show, ("", 0.95), ('the different Other Officers on "Cases by pair of Officers" where Officers is "Ann Lee"', 0.8))
    assert beside.kind == ANSWERED and set(beside.rows) == {("Bo Day",), ("Cy Fox",)} and "by pair of" in beside.read_as, (beside.rows, beside.read_as)
    # a read of one cell that takes the first of several is no answer there: who worked with her is both
    assert 'Other Officers on "Cases by pair of Officers" where Officers is "Ann Lee"' not in beside.listed_read_as and beside.listed_read_as
    # its choice undecided too, where the own answer is a cell that names her; a count's figure names nobody, and stands
    pair = ('the different Other Officers on "Cases by pair of Officers" where Officers is "Ann Lee"', 0.4)
    unsure, _sent = _asked_of_items("who has worked with Ann Lee?", "ib", show, ('the different Officers on "Cases"', 0.95), pair)
    assert unsure.kind != ANSWERED and set(unsure.rows) == {("Bo Day",), ("Cy Fox",)}, (unsure.kind, unsure.rows, unsure.read_as)
    counted, _sent = _asked_of_items("did Ann Lee ever work with someone?", "ib", {"form": "agg", "aggregate": "count", "value": "'Ann Lee'", "filter": "Officers"}, ("", 0.95), pair)
    assert counted.rows == ((4,),) and "by pair of" not in counted.read_as, (counted.kind, counted.rows, counted.read_as)
    lists = [json.loads(body["input"][len("STATE:\n"):]) for body in transport.bodies if "items" in body["questions"]]
    assert lists == [{"question": "who has worked with Ann Lee?", "columns whose cells list several items": [{"header": "Officers", "cells": ["Ann Lee, Bo Day", "Cy Fox, Ann Lee", "Ann Lee, Cy Fox"]}],
                      "other columns": ["Case", "Days"]}], "one call: the sheet laid out by its items lists none"
    days = {"form": "agg", "aggregate": "sum", "measure": "Days", "value": "'Ann Lee'", "filter": "Officers"}
    likelier, _sent = _asked_of_items("how many days did Ann Lee's cases take", "ia", days, ("", 0.6), ('the total of Days on "Cases by item of Officers" where Officers is "Ann Lee"', 0.9))
    assert likelier.kind == ANSWERED and likelier.rows == ((18.0,),) and "by item of" in likelier.read_as, (likelier.rows, likelier.read_as)
    kept, _sent = _asked_of_items("how many days did Ann Lee's cases take", "ia", days, ("", 0.95), ('the total of Days on "Cases by item of Officers" where Officers is "Ann Lee"', 0.7))
    assert "by item of" not in kept.read_as and kept.mark > likelier.mark - 0.5, kept.read_as
    rows_asked, transport = _asked_of_items("how many days did the cases take", NONE, days, ("", 0.95), ("the total of Days", 0.9))
    assert "by item of" not in rows_asked.read_as and not any(" by item of " in text or " by pair of " in text for body in transport.bodies if "reading" in body["questions"] for text in body["questions"]["reading"]["criteria"].values())
    _said, transport = _asked_of_items("how many days did the cases take", "ia", days, ("", 0.95), ("the total of Days", 0.9), rows=[[row[0], row[2]] for row in OFFICERS])
    assert not any("items" in body["questions"] for body in transport.bodies)


ROTA = [["Shift", "Hall", "Mon", "Tue", "Wed"], ["Early", "North", "Ann", "Bo", "Ann"], ["Late", "North", "Bo", "-", "Cy"], ["Night", "North", "Cy", "Ann", "Bo"], ["Early", "South", "Cy", "Cy", "Bo"], ["Late", "South", "Di", "Bo", "Ann"]]


def _with_peers(rows, *headings, name="Rota", unsaid=None):
    """(the sheet's preparation where the loading reads the columns under ``headings`` as peers, and the text ``unsaid`` as
    saying there is none in every column it is asked of, the transport)."""
    def rule(key, question, state):
        if set(question["criteria"]) != {"peer", "own"}:
            return {option: 0.9 for option, said in question["criteria"].items() if unsaid and said == f'"{unsaid}"'}
        return {"peer": 0.97} if state["columns"][key]["heading"] in headings else {"own": 0.97}
    _use_fake_reader()
    transport = FakeTransport(rule)
    return _with_transport(transport, lambda: prepare(_workbook(rows, name=name))), transport


def test_the_columns_that_hold_one_sort_of_thing_are_asked_of_at_the_loading() -> None:
    """A rota's names stand under its days, and "on which days does Ann work" had no column of days to list: a heading is
    no value (WikiTableQuestions csv/204-csv/766.csv, a column a city, 2026-12-25). Whether "Mon" is one of several like
    it or, as "Hall" is, a fact of its own is what the words mean, so the loading asks of each column of words of a table
    with two or more, a call a table, tables headed alike once; and the sheet is laid out by the cells of those read as
    peers, each of its columns from the headings on each cell's own (CatalogTable.first). Contrastive: read as peers no
    likelier than not, or one alone, no sheet is laid out so. Negative: a table with one column of words asks nothing."""
    from engine.program.closed import PEER_COLUMNS, PEER_FLOOR, peer_records, peers_read
    from engine.sheet.arranged import tables_shown
    records = lambda *held: peer_records(tables_shown(compile_workbook(_workbook(*held[:1], name="Rota", more=held[1:]))))     # noqa: E731
    [(state, questions, keys)] = records(ROTA)
    assert state["table"] == "Rota" and state["columns"]["c02"] == {"heading": "Mon", "cells": ["Ann", "Bo", "Cy", "Di"]} and state["columns"]["c03"] == {"heading": "Tue", "cells": ["Bo", "Ann", "Cy"]}, "no dash is shown"
    assert keys == {f"c{at:02d}": [("Rota", 0, at + 1)] for at in range(5)} and all(set(question["criteria"]) == {"peer", "own"} for question in questions.values())
    assert peers_read({"c02": {"peer": PEER_FLOOR + 0.01}, "c03": {"peer": PEER_FLOOR, "own": 1 - PEER_FLOOR}}, keys) == [("Rota", 0, 3)], "as likely its own is no peer"
    [(_state, _questions, keys)] = records(ROTA, *({"name": name, "rows": ROTA} for name in ("June", "July")))
    assert keys["c02"] == [("Rota", 0, 3), ("June", 0, 3), ("July", 0, 3)], "tabs headed alike are asked of once"
    [(state, _questions, _keys)] = records([["Name", *(f"Day {at}" for at in range(PEER_COLUMNS + 5))], *([f"n{row}", *("PAL"[(row + at) % 3] for at in range(PEER_COLUMNS + 5))] for row in range(5))])
    assert len(state["columns"]) == PEER_COLUMNS
    # words beside figures: the figures are shown and not asked of
    [(state, questions, _keys)] = records(ROWS)
    assert list(state["columns"]) == ["c00", "c01", "c02", "c03", "c04"] and list(questions) == ["c00", "c01"]
    assert records([["Place", "Rate"], ["a", 1.5], ["b", 2.5], ["c", 3.5]]) == []
    prepared, transport = _with_peers(ROTA, "Mon", "Tue", "Wed")
    assert [(way.way, [(table.tab, table.first) for table in way.catalog.tables]) for way in prepared.arranged.values()] == [("by cell", [("Rota by cell", 3)])]
    assert sum("peer" in question["criteria"] for body in transport.bodies for question in body["questions"].values()) == 5 and all(table.first == 0 for table in prepared.catalog.tables)
    for headings in ((), ("Mon",)):
        assert not _with_peers(ROTA, *headings)[0].arranged


def test_what_says_there_is_none_in_a_laid_out_column_says_so_of_its_cells() -> None:
    """"None" on a rota's Tuesday is a shift nobody works, as the loading reads of the column "Tue" (closed.none_record);
    laid out by its cells the sheet holds it under another header, "Cell", where nothing said so, and it was one of the
    people (2026-12-25). It says so there too, for the cells of every column laid out, one whose own texts are too few to
    be asked of among them. Contrast: a text that says so in a column of the line's own. Negative: a sheet whose texts say
    no such thing."""
    rota = [["Shift", "Hall", "Mon", "Tue", "Wed"], ["Early", "North", "Ann", "None", "Bo"], ["Late", "South", "Bo", "Ann", "None"], ["Night", "East", "Cy", "Bo", "None"], ["Swing", "West", "Di", "Cy", "Bo"]]
    prepared, transport = _with_peers(rota, "Mon", "Tue", "Wed", unsaid="None")
    [table] = prepared.arranged["by cell"].catalog.tables
    assert prepared.nones == {"tue": ("none",)}, "Wednesday's two different texts are asked nothing"
    assert table.gaps == ("none",) and sum(held == "none" for held in table.folds[table.cell_column]) == 3 and len(table.lines) == 12
    halls = [[*row[:1], "None" if row[1] == "East" else row[1], *("Di" if cell == "None" else cell for cell in row[2:])] for row in rota]
    for rows, said in ((halls, "None"), (rota, None)):
        [table] = _with_peers(rows, "Mon", "Tue", "Wed", unsaid=said)[0].arranged["by cell"].catalog.tables
        assert table.gaps == () and table.cell_column is not None, (said, table.none_texts)


def _asked_of_cells(question, prepared, wanted, own, laid, way=NONE, stands=NONE):
    """(the answer, the transport) of ``question`` where the cells call reads ``way`` and ``stands``, the reading call as
    ``wanted`` says, and the choice gives the first line of the sheet's own layout that holds own[0] own[1] and that of the
    sheet laid out by its cells, or by the items of those, that holds laid[0] laid[1]; none where no line does."""
    def rule(name, asked, state):
        if name in ("cells", "stands_with"):
            option = way if name == "cells" else stands
            return {option: 0.9} if option in asked["criteria"] else {}
        if name == "reading":
            texts = {option: text for option, text in asked["criteria"].items() if option != NONE}
            line, share = laid if any(" by cell" in text for text in texts.values()) else own
            held = next((option for option, text in texts.items() if line in text), None)
            return {NONE: 0.9} if held is None else {held: share}
        option = _option(asked, wanted[name]) if name in wanted else None
        return {option: 0.8, NONE: 0.15} if option is not None and NONE in asked["criteria"] else {option: 0.9} if option is not None else {NONE: 0.9} if NONE in asked["criteria"] else {}
    transport = FakeTransport(rule)
    return _with_transport(transport, lambda: answer(question, prepared, RequestTables(prepared.catalog))), transport


def test_a_question_about_headings_is_asked_of_the_sheet_laid_out_by_its_cells() -> None:
    """"In which cities did she win?" of a table with a column a city was the winners of one of them (WikiTableQuestions
    csv/204-csv/766.csv, 2026-12-25). Where the cells call reads a question as about the headings, about what stands under
    several of them, or about what stands with every one of several things, the sheet laid out by its cells is asked too,
    and the likelier of the two answers is served; where the cells list several things each, the sheet of those items.
    What the question stands with is asked in the kinds call of that sheet alone. Contrastive: a question that reads what
    stands under one heading is asked of the sheet as it lies, where that is decided. Negative: a sheet with no such
    columns is sent no cells call, and its kinds call is what it was."""
    from engine.program.closed import kinds_record
    prepared, _loading = _with_peers(ROTA, "Mon", "Tue", "Wed")
    days = {"form": "show", "shown": "Column heading", "value": "'Ann'", "filter": "Cell"}
    line = 'the different Column heading on "Rota by cell" where Cell is "Ann"'
    said, transport = _asked_of_cells("on which days does Ann work", prepared, days, ("", 0.6), (line, 0.9), way="ga")
    assert said.kind == ANSWERED and said.rows == (("Mon",), ("Wed",), ("Tue",)) and said.read_as == line, (said.kind, said.rows, said.read_as)
    # a read of one cell that takes the first of several, and a list of the sheet's own lines, are no answers there
    assert not any(text.startswith("Column heading on") and text.endswith('Cell is "Ann"') or text.startswith("the different Hall on") and "Cell" not in text for text in said.listed_read_as), said.listed_read_as
    [asked] = [body for body in transport.bodies if "cells" in body["questions"]]
    assert json.loads(asked["input"][len("STATE:\n"):]) == {"question": "on which days does Ann work", "tables": [{"headings": ["Mon", "Tue", "Wed"], "cells under them": ["Ann", "Bo", "Cy", "Di"], "other columns": ["Shift", "Hall"]}]}
    assert ["stands_with" in body["questions"] for body in transport.bodies if "kept_groups" in body["questions"]].count(True) == 1, "the kinds call of the sheet laid out by its cells alone"
    kept, _sent = _asked_of_cells("on which days does Ann work", prepared, days, ("", 0.95), (line, 0.7), way="ga")
    assert "by cell" not in kept.read_as, kept.read_as
    laid = lambda transport: any(" by cell" in text for body in transport.bodies if "reading" in body["questions"] for text in body["questions"]["reading"]["criteria"].values())     # noqa: E731
    one, transport = _asked_of_cells("who works on Tuesday", prepared, {"form": "show", "shown": "Tue"}, ('the different Tue on "Rota"', 0.9), ("", 0.9))
    assert one.read_as == 'the different Tue on "Rota"' and not laid(transport)
    every, transport = _asked_of_cells("who works every day", prepared, {"form": "show", "shown": "Cell"}, ("", 0.6), ('the different Cell on "Rota by cell", each with every different Column heading', 0.9), stands="sa")
    assert laid(transport) and every.kinds and every.rows == (("Ann",), ("Bo",), ("Cy",)) and "each with every different Column heading" in every.read_as, (every.rows, every.read_as)
    # two people in a cell: each a line, beside the day
    duty = [["Time", "Mon", "Tue"], ["9:00", "Ann, Bo", "Cy"], ["12:00", "Cy, Ann", "Bo, Cy"], ["15:00", "Bo", "Ann, Cy"], ["18:00", "Di", "Bo"]]
    pairs, _loading = _with_peers(duty, "Mon", "Tue", name="Duty")
    assert [(way.way, [(table.tab, table.first) for table in way.catalog.tables]) for way in pairs.arranged.values()] == \
        [("by item", [("Duty by cell by item of Cell", 2)]), ("by pair", [("Duty by cell by pair of Cell", 2)]), ("by cell", [("Duty by cell", 2)])]
    slots = {"form": "agg", "aggregate": "count", "value": "'Ann'", "filter": "Cell"}
    counted, _sent = _asked_of_cells("how many slots does Ann have", pairs, slots, ("", 0.5), ('the number of cells on "Duty by cell by item of Cell" where Cell is "Ann"', 0.9), way="gb")
    assert counted.rows == ((3,),) and counted.read_as == 'the number of cells on "Duty by cell by item of Cell" where Cell is "Ann"', (counted.rows, counted.read_as)
    plain, _loading = _with_peers(ROTA)
    _said, transport = _asked_of_cells("on which days does Ann work", plain, days, ("", 0.9), (line, 0.9), way="ga")
    assert not any("cells" in body["questions"] or "stands_with" in body["questions"] for body in transport.bodies)
    state, questions = kinds_record("who works every day", prepared.catalog)
    assert kinds_record("who works every day", prepared.catalog, True) == (state, {**questions, "stands_with": kinds_record("who works every day", prepared.catalog, True)[1]["stands_with"]}) and "stands_with" not in questions


def test_what_a_question_denies_of_the_cells_is_absent_from_all_of_them() -> None:
    """"On which days is Ann not working?" of a rota laid out by its cells was every day someone else works: the reading
    call read "not" as another value than Ann, a day stands on a line for each of its cells, and the absence call read none
    (a made-up rota, 2026-12-25). There what is denied is absent from every cell of the day. Contrastive: the same reading
    of a sheet whose lines are its own keeps "other than", and one that denies nothing has no absence."""
    from engine.program.closed import absence_scores
    prepared, _loading = _with_peers(ROTA, "Mon", "Tue", "Wed")
    [laid] = [way.catalog for way in prepared.arranged.values()]
    [table] = laid.tables
    read = {"comparison:!=": 1.5, f"filter:{table.id}.3": 2.0, f"value:{table.id}.3=ann": 2.0}
    asked = absence_scores(read, {}, None, "on which days is Ann not working", laid)
    assert asked[f"absent:{table.id}"] == 1.5 and asked["comparison:!="] == 0.0, asked
    table.first = 0
    assert absence_scores(read, {}, None, "on which days is Ann not working", laid) == read
    table.first = 3
    assert absence_scores({**read, "comparison:!=": -1.0}, {}, None, "on which days is Ann working", laid) == {**read, "comparison:!=": -1.0}


def test_which_lines_a_mark_sets_apart_is_asked_of_the_question() -> None:
    """"What was the average attendance for the road games?" of opponents written "@ Elm" and "Elm" was the average of two
    opponents' lines: no word of the question is written in the cells, and what "@" says of a game was asked nowhere
    (WikiTableQuestions csv/203-csv/336.csv, the generated sweep, 2026-12-25). Each mark a column tells its cells apart by
    is asked about in a call of its own (closed.marks_record), and the kinds list holds the lines with it, or those
    without, as the call reads the question. Contrastive: a question read as about all rows is answered from all.
    Negative: a sheet with no such column is sent no such call."""
    games = [["Game", "Opponent", "Crowd"], ["g1", "@ Elm", 10.0], ["g2", "Oak", 20.0], ["g3", "@ Oak", 40.0], ["g4", "Elm", 80.0], ["g5", "@ Fir", 160.0], ["g6", "Fir", 320.0], ["g7", "Yew", 640.0]]

    def asked(question, read, line, rows=games):
        def rule(name, asked, state):
            if name == "mark_0":
                return {read: 0.9, NONE: 0.05}
            if name == "reading":
                texts = {option: text for option, text in asked["criteria"].items() if option != NONE}
                held = next((option for option, text in texts.items() if line in text), None)
                return {held: 0.95} if held else {NONE: 0.95}
            wanted = {"form": "agg", "aggregate": "average", "measure": "Crowd"}
            option = _option(asked, wanted[name]) if name in wanted else None
            return {option: 0.9} if option is not None else {NONE: 0.9} if NONE in asked["criteria"] else {}
        _use_fake_reader()
        prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(rows, name="Season")))
        transport = FakeTransport(rule)
        return _with_transport(transport, lambda: answer(question, prepared, RequestTables(prepared.catalog))), transport
    road, transport = asked("what was the average crowd for the road games?", "ma", 'the average of Crowd on "Season" where Opponent starts with "@"')
    assert road.kind == ANSWERED and road.rows == ((70.0,),) and road.read_as == 'the average of Crowd on "Season" where Opponent starts with "@"', (road.rows, road.read_as)
    marks = [json.loads(body["input"][len("STATE:\n"):]) for body in transport.bodies if "mark_0" in body["questions"]]
    assert marks == [{"question": "what was the average crowd for the road games?",
                      "marks": [{"column": "Opponent", "mark": "@", "cells with it": ["@ Elm", "@ Oak", "@ Fir"], "cells without it": ["Oak", "Elm", "Fir"]}]}], marks
    home, _sent = asked("what was the average crowd when they hosted?", "mb", 'the average of Crowd on "Season" where Opponent does not start with "@"')
    assert home.kind == ANSWERED and home.rows == ((265.0,),), (home.rows, home.read_as)
    every, sent = asked("what was the average crowd?", NONE, 'the average of Crowd on "Season"')
    assert every.kind == ANSWERED and round(every.rows[0][0], 3) == 181.429 and not any("starts with" in line for line in every.listed_read_as), (every.rows, every.listed_read_as)
    _said, sent = asked("what was the average crowd?", "ma", 'the average of Crowd on "Season"', [[row[0], row[1].removeprefix("@ "), row[2]] for row in games])
    assert not any("mark_0" in body["questions"] for body in sent.bodies)


SEASON = [["Game", "Opponent", "Result", "Crowd"], ["g1", "Elm", "W 27–24", 100.0], ["g2", "Oak", "L 10–31", 200.0], ["g3", "Fir", "W 14–13", 300.0], ["g4", "Ash", "T 7–7", 400.0],
          ["g5", "Yew", "W 40–3", 600.0], ["g6", "Bay", "L 20–21", 700.0]]


def _asked_of_figures(question, answers, wanted, line, rows=SEASON):
    """(the answer, the transport) of ``question`` where each question ``answers`` names is answered by the option it
    gives, the reading call as ``wanted`` says, and the choice gives the line that reads ``line``, or none."""
    def rule(name, asked, state):
        if name in answers:
            return {answers[name]: 0.9, NONE: 0.05}
        if name == "reading":
            held = next((option for option, text in asked["criteria"].items() if option != NONE and line in text), None)
            return {held: 0.95} if held else {NONE: 0.95}
        option = _option(asked, wanted[name]) if name in wanted else None
        return {option: 0.9} if option is not None else {NONE: 0.9} if NONE in asked["criteria"] else {}
    _use_fake_reader()
    prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(rows, name="Season")))
    transport = FakeTransport(rule)
    return _with_transport(transport, lambda: answer(question, prepared, RequestTables(prepared.catalog))), transport


def test_what_the_figures_of_a_cell_say_together_is_asked_of_the_question() -> None:
    """"How many of the games was decided by a single run" and "what percentage of its games did the 1961 team win" name
    neither figure of "27–24", and no header says what the two are: the reading call, shown "Result #1" and "Result #2",
    held one of them against the number (the generated sweep over WikiTableQuestions' training tables, 2026-12-25). A
    column whose cells join two figures by a dash is asked about in a call of its own (closed.figures_record): what the
    question makes of the two together, and whether it keeps lines by that: by how far apart they are, their sum or the
    one's share of both, against a number it states, a share in words among them ("more than half of the points").
    Contrastive: a question read as about neither is answered as it was. Negative: a sheet with no such column is sent
    no such call."""
    counted = {"form": "agg", "aggregate": "count", "answer_type": "count"}
    for question, answers, wanted, line, right in (
            ("how many games were decided by a single point?", {"together_0": "fa", "kept_0": "kb"}, counted, "Result #1 and Result #2 are exactly 1 apart", 2),
            ("how many games ended level?", {"kept_0": "ka"}, counted, "Result #1 is equal to Result #2", 1),
            ("how many games were decided by 3 points or fewer?", {"together_0": "fa", "kept_0": "kc"}, {**counted, "comparison": "<="}, "Result #1 and Result #2 are at most 3 apart", 4),
            ("in how many games did the two teams score over 41 points between them?", {"together_0": "fc", "kept_0": "kd"}, {**counted, "comparison": ">"}, "the number of lines on \"Season\" where Result #1 plus Result #2 is above 41", 2),
            ("in how many games did they score more than half of the points?", {"together_0": "fb", "kept_0": "ke", "stated_share": "w00"}, {**counted, "comparison": ">"},
             "the number of lines on \"Season\" where Result #1 as a share of Result #1 plus Result #2 is above 0.5", 3),
            ("what was the average margin?", {"together_0": "fa"}, {"form": "agg", "aggregate": "average", "answer_type": "number"}, "the average of the gap between Result #1 and Result #2", 63 / 6),
            ("what share of all the points did they score?", {"together_0": "fb"}, {"form": "calc", "answer_type": "percent"}, "the total of Result #1 on \"Season\", over the total of Result #1 plus Result #2", 118 / 217)):
        said, transport = _asked_of_figures(question, answers, wanted, line)
        assert said.kind == ANSWERED and line in said.read_as and abs(said.rows[0][0] - right) < 1e-9, (question, said.kind, said.rows, said.read_as)
    states = [json.loads(body["input"][len("STATE:\n"):]) for body in transport.bodies if "together_0" in body["questions"]]
    assert states == [{"question": "what share of all the points did they score?", "columns": [{"column": "Result", "cells": ["W 27–24", "L 10–31", "W 14–13"]}],
                       "other columns": ["Game", "Opponent", "Crowd", "Result #"]}], states
    crowd, transport = _asked_of_figures("what was the average crowd?", {}, {"form": "agg", "aggregate": "average", "measure": "Crowd", "answer_type": "number"}, "the average of Crowd")
    assert crowd.kind == ANSWERED and round(crowd.rows[0][0], 3) == 383.333 and not any("apart" in text or "gap" in text for text in crowd.listed_read_as), (crowd.rows, crowd.listed_read_as)
    assert any("together_0" in body["questions"] for body in transport.bodies)
    _said, transport = _asked_of_figures("what was the average crowd?", {}, {}, "the average of Crowd", rows=[[row[0], row[1], row[3]] for row in SEASON])
    assert not any("together_0" in body["questions"] for body in transport.bodies)


def test_what_the_figures_call_reads_joins_the_kinds_lists_reading() -> None:
    """Each answer of the figures call on the coordinates the decoder reads it by (closed.figures_scores): a question that
    keeps lines by what the two say asks no figure of them ("the games won by three points or less" were counted by their
    different figures), so neither is a measure of it, unless it asks another figure of the two ("the points scored in
    the games won by over 20"); three figures are added across. A figure held against a number keeps lines only where
    the question states one, and an answer held below none joins nothing."""
    from engine.program.closed import figures_fields, figures_scores
    from engine.program.names import FIGURES_APART, FIGURES_LINES, FIGURES_ONE, FIGURES_PART, SLOT_FIGURES
    asked = {"together_0": [("t0", (4, 5))], "kept_0": [("t0", (4, 5))]}
    sure = lambda option: {option: 0.9, NONE: 0.05}     # noqa: E731
    read = lambda scores, **answers: {name for name, score in figures_scores(scores, figures_fields({f"{field}_0": sure(option) for field, option in answers.items()}, asked)).items() if score > 0} - set(scores)     # noqa: E731
    measured, kept = {"measure:t0.4", "measure:t0.5"}, {"filter:t0.4", "filter:t0.5"}
    of = lambda *value: coordinate(SLOT_FIGURES, *value)     # noqa: E731
    assert read({}, together="fa") == {"row_op:-", of(FIGURES_APART)} | measured and read({}, together="fa", kept="kb") == {of(FIGURES_ONE)} | kept
    assert read({}, kept="ka") == {"pair:same", "comparison:=", "comparison:=@t0.4"} | kept
    assert read({}, together="fb") == {of(FIGURES_PART)} | measured and read({}, together="fc") == {"row_op:+"} | measured
    bounded = {"number:20": 1.0, "comparison:>": 1.0}
    assert read(bounded, together="fa", kept="kc") == read(bounded, kept="kc") == {of(FIGURES_LINES, "-")} | kept
    assert read(bounded, together="fc", kept="kd") == {of(FIGURES_LINES, "+")} | kept and read(bounded, together="fb", kept="ke") == {of(FIGURES_LINES, "/")} | kept
    assert read(bounded, together="fc", kept="kc") == {"row_op:+", of(FIGURES_LINES, "-")} | measured | kept
    assert read(bounded, together="fc") == {"row_op:+"} | measured and read({}, together="fa", kept="kc") == read({}, together="fa"), "no number is stated to keep lines by"
    three = figures_scores({}, figures_fields({"together_0": sure("fc")}, {"together_0": [("t0", (4, 5, 6))]}))
    assert {name for name, score in three.items() if score > 0} == {"row_op:across", "peers:t0=4,5,6", "measure:t0.4", "measure:t0.5", "measure:t0.6"}, three
    assert figures_scores({"form:agg": 1.0}, figures_fields({"together_0": {"fa": 0.3, NONE: 0.6}}, asked)) == {"form:agg": 1.0}


TARGETS = [["Rep", "Sold", "Target", "Returned"], ["Avela", 420.0, 300.0, 12.0], ["Bruno", 180.0, 250.0, 40.0], ["Celia", 305.0, 300.0, 9.0], ["Darko", 610.0, 290.0, 75.0], ["Edda", 150.0, 640.0, 4.0]]


def test_lines_kept_by_a_figure_of_two_columns_are_told_from_the_figure_asked() -> None:
    """"How many games did they win by more than 10 points" was read as asking the margin: fifty totals and averages of it
    over those games were listed, and no count of them (the lines call and the figures call, 2026-12-25). The lines call
    asks whether the figure of two columns keeps the lines against a number the question states (closed.LINE_KEPT): the
    two are then conditions' columns and no measures. A share stated in words is such a number. Contrastive: read as
    asking the figure, the two are its measures as before, and so where the question states no number. Negative: the
    margin of one cell's two figures, which the figures call has read as keeping the lines, is no measure to this one."""
    from engine.program.closed import LinesRecord, lines_scores
    from engine.program.names import FIGURES_APART, FIGURES_LINES, SLOT_FIGURES
    counted = {"form": "agg", "aggregate": "count", "answer_type": "count"}
    sold, returned = {"pair_first": "Sold", "pair_second": "Target"}, {"pair_first": "Returned", "pair_second": "Sold"}
    for question, answers, wanted, line, right in (
            ("how many reps sold at least 100 above their target?", {"line_pair": "pd", "line_kept": "ka"}, {**counted, **sold, "comparison": ">="}, "the number of lines on \"Season\" where Sold minus Target is at least 100", 2),
            ("how many reps had over a tenth of their sales returned?", {"line_pair": "pe", "line_kept": "kb", "stated_share": "w11"}, {**counted, **returned, "comparison": ">"},
             "the number of lines on \"Season\" where Returned over Sold is above 0.1", 2),
            ("how far above target were they on average?", {"line_pair": "pd"}, {"form": "agg", "aggregate": "average", "answer_type": "number", **sold}, "the average of Sold minus Target on \"Season\"", -23.0)):
        said, _transport = _asked_of_figures(question, answers, wanted, line, rows=TARGETS)
        assert said.kind == ANSWERED and line in said.read_as and abs(said.rows[0][0] - right) < 1e-9, (question, said.kind, said.rows, said.read_as)
    sure = lambda option: {option: 0.9, NONE: 0.05}     # noqa: E731
    record = LinesRecord({}, {}, {"a": "t0.1", "b": "t0.2"}, {})
    read = lambda scores, **fields: {name for name, score in lines_scores(scores, record, {"pair_first": sure("a"), "pair_second": sure("b"), **{name: sure(option) for name, option in fields.items()}}).items() if score > 0} - set(scores)     # noqa: E731
    bounded, columns, of = {"number:100": 1.0, "comparison:>=": 1.0}, {"filter:t0.1", "filter:t0.2"}, lambda *value: coordinate(SLOT_FIGURES, *value)     # noqa: E731
    asked = {"row_op:-", of(FIGURES_APART), "measure:t0.1", "measure:t0.2", "calc_left:measure:t0.1"}
    assert read(bounded, line_pair="pd", line_kept="ka") == {of(FIGURES_LINES, "-"), "comparison:>=@t0.1"} | columns
    assert read(bounded, line_pair="pe", line_kept="kb") == {of(FIGURES_LINES, "/"), "comparison:>=@t0.1"} | columns
    assert read(bounded, line_pair="pd", line_kept="kb") == read(bounded, line_pair="pd") == read({}, line_pair="pd", line_kept="ka") == asked
    assert read({**bounded, of(FIGURES_LINES, "-"): 1.0}, line_pair="pd") == set(), "the figures call has read the lines kept so"


def test_a_line_of_rates_headed_by_its_own_column_is_asked_and_set_apart() -> None:
    """Fresh dev FD-0458 and FD-0460 (Washington's local tax distributions, tables 16C and 16E): under the header a
    line labelled by the key column's own heading, "County", holds each tax's rate (0.001), above the counties' amounts,
    each county once. The group question was asked only of a column one of whose values stood on three lines or more,
    so the rate line stayed a record: "the number of counties receiving emergency communications distributions" counted
    it (24 for 23) and the average LIFT distribution averaged it. Every key or label column of text is asked which of
    its values stand for several of the others (the Accuracy review's mode i, 2026-12-18: 2 answers right, none lost on
    the 1,342 dev questions); the API holding "County" a group sets its line apart. Contrastive: the API holding every
    value one of the kinds, and the same column with a county in the rate line's place, compile as before."""
    from engine.program.closed import group_records
    counties = ["Adams", "Asotin", "Benton", "Chelan", "Clallam", "Clark", "Cowlitz", "Douglas", "Ferry", "Grant", "Island", "King"]

    def sheet(label):
        rows = [["Amounts for all Local Taxing Districts in Each County - Fiscal Year 2024", None, None, None],
                [None, "Zoo & Aquarium", "Em. Communications", "Mental Health"], [label, 0.001, 0.001, 0.001]]
        for at, county in enumerate(counties):
            rows.append([county, None if at % 3 else 1000.25 + at, 50000.5 + 731 * at if at % 4 else None, 2000.75 + 17 * at])
        return rows

    rows = sheet("County")
    asked = group_records(_catalog(rows))
    assert [(state["column"], sorted(state["values"].values())) for state, *_ in asked] == [("A", sorted(["County", *counties]))], asked

    def rule(name, question, state):
        if "values" not in state:
            return {}
        return {"group": 0.95} if state["values"][name] == "County" else {"one": 0.95}

    def emergency(prepared):
        table = prepared.catalog.tables[0].table
        return sum(1 for line in table.lines if line.cells.get(2) is not None and line.cells[2].value is not None)

    _use_fake_reader()
    named = _with_transport(FakeTransport(rule), lambda: prepare(_workbook(rows)))
    table = named.catalog.tables[0].table
    assert named.groups == {"Orders": {1: {"County": 0.95}}}, named.groups
    assert [line.cells[0].value for line in table.printed] == ["County"] and len(table.lines) == len(counties)
    assert emergency(named) == 9, "the counties with an emergency communications amount, the rate line not among them"
    # contrastive: the API holds no value a group, and the rate line stays a record as before
    silent = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(rows)))
    assert silent.groups == {} and not silent.catalog.tables[0].table.printed and emergency(silent) == 10
    # near-identical: a county in the rate line's place, which the API holds one of the kinds, stays a record
    near = _with_transport(FakeTransport(rule), lambda: prepare(_workbook(sheet("Kittitas"))))
    assert near.groups == {} and not near.catalog.tables[0].table.printed and emergency(near) == 10


def test_a_line_naming_several_things_is_one_of_the_tables_own() -> None:
    """The generated sweep, 2026-12-25: of the second place two couples shared, "Ana and Ben/Cy and Di", the group
    question rightly says that it stands for two of the column's values, and the week it stands on was set apart as
    their summary: "number of wins for each couple" gave its winner one win of two. A regions' column over counties, a
    remainder ("All other") and an employee of "Sales and Marketing" lost their lines so. The line itself is asked of,
    whole, beside plain lines of its table, and a value on a line of the table's own marks no summary; an overall
    figure's still does, and a table none of whose values stands for others asks nothing more."""
    from engine.program.closed import group_line_records
    pairs = ("Ana and Ben", "Cy and Di", "Eve and Flo", "Gus and Hal")
    rows = [["Week", "Room", "Winners", "Second"], [1, "Kitchen", pairs[0], f"{pairs[1]}/{pairs[2]}"], [2, "Hall", pairs[1], pairs[0]],
            [3, "Attic", pairs[2], pairs[1]], [4, "Porch", pairs[0], pairs[3]], [5, "Study", pairs[3], pairs[2]], [6, "Cellar", pairs[2], pairs[0]]]
    shared = f"{pairs[1]}/{pairs[2]}"
    catalog = _catalog(rows)
    (state, questions, tab, keys), = group_line_records(catalog, {("Orders", 4): [(shared,)]})
    assert tab == "Orders" and keys == {"l00": (4, (shared,))}
    assert state["columns"] == rows[0] and state["lines"] == {"l00": ["1", "Kitchen", pairs[0], shared]}
    assert len(state["examples"]) == 5 and all(shared not in line for line in state["examples"])
    assert shared in questions["l00"]["instructions"] and pairs[3] in questions["l00"]["instructions"] and set(questions["l00"]["criteria"]) == {"own", "sum", "about"}
    assert group_line_records(catalog, {}) == [], "no value stands for others: nothing is asked"

    def rule(line):
        def said(name, question, state):
            if "values" in state:
                return {"group": 0.8} if "/" in state["values"][name] else {"one": 0.97}
            if "lines" in state and name in state["lines"]:
                return {line: 0.97}
            return {}
        return said

    _use_fake_reader()
    transport = FakeTransport(rule("own"))
    prepared = _with_transport(transport, lambda: prepare(_workbook(rows)))
    assert prepared.groups == {} and not prepared.catalog.tables[0].table.printed and len(prepared.catalog.tables[0].table.lines) == 6
    assert sum("examples" in json.loads(body["input"][len("STATE:\n"):]) and "lines" in json.loads(body["input"][len("STATE:\n"):]) for body in transport.bodies) == 1
    # contrastive: the API holding the line an overall figure of others, or one about the whole list (an election's
    # "Majority", which is a figure for no lines of it), its value stands with the group question's probability
    for line in ("sum", "about"):
        summed = _with_transport(FakeTransport(rule(line)), lambda: prepare(_workbook(rows)))     # noqa: B023
        assert summed.groups == {"Orders": {4: {shared: 0.8}}}, line


def test_every_column_is_asked_its_groups_and_one_request_once() -> None:
    """The first draft asked the first 16 such columns of a workbook in the tables' order, so whether a question's
    table was read depended on where its tab stood (the Accuracy review, 2026-12-16: epa's automotive trends has 34,
    the 18 past the cap on the table its questions read). Every column is asked; two columns of one header and one
    value list (a district column on each year's tab) make one request, asked once and applied to each. Contrast: a
    column of the same header and other values is its own request."""
    def tab(name, places):
        rows = [["Year", "District", "Pupils"]]
        for year in (2021, 2022, 2023):
            rows += [[year, place, 100 + at + year % 7] for at, place in enumerate(places)] + [[year, "All districts", 999]]
        return {"name": name, "rows": rows}

    places = ["North", "South", "East", "West"]
    tabs = [tab(f"y{at}", places) for at in range(18)] + [tab("other", ["Hill", "Dale", "Vale", "Glen"])]
    workbook = workbook_from_json({"name": "book", "tabs": tabs})

    def rule(name, question, state):
        if "values" not in state:
            return {}
        return {"group": 0.97} if state["values"][name] == "All districts" else {"one": 0.97}
    _use_fake_reader()
    transport = FakeTransport(rule)
    prepared = _with_transport(transport, lambda: prepare(workbook))
    asked = [json.loads(body["input"][len("STATE:\n"):]) for body in transport.bodies]
    asked = [state for state in asked if "values" in state]
    assert len(asked) == 2, f"one request for the 18 alike columns and one for the other: {len(asked)}"
    assert set(prepared.groups) == {f"y{at}" for at in range(18)} | {"other"}, sorted(prepared.groups)
    assert all(held == {2: {"All districts": 0.97}} for held in prepared.groups.values()), prepared.groups


def test_a_stated_summary_leaves_the_reading_request_of_a_question_naming_another_value_as_it_was() -> None:
    """Fresh dev FD-0351 (2026-12-16, A9): once the loading held "United States" a summary of the states, the reading
    call's line question offered each week's United States line by its label ("line '2017-05-13 united states predicted
    (weighted) all causes'"), first, and a question naming Alabama was read on one. A stated line is named by its value
    (tests/test_program.py test_a_stated_summary_is_named_by_its_value_never_by_its_label): the reading request of a
    question naming another value is the request the table with no summary makes, field for field. Fails on the first
    A9 draft, whose request offered the six stated lines' labels in place of the records' own."""
    rows = [["Week Ending Date", "State", "Type", "Outcome", "Observed Number", "Upper Bound Threshold"]]
    for week in ("2017-05-06", "2017-05-13", "2017-05-20"):
        for kind in ("Predicted (weighted)", "Unweighted"):
            total = 0
            for at, state in enumerate(("Alabama", "Alaska", "Arizona", "Arkansas")):
                observed = 900 + 37 * at + (week[-1] == "3") * 11 + (kind == "Unweighted") * 5
                total += observed
                rows.append([week, state, kind, "All causes", observed, observed - 20 + at])
            rows.append([week, "United States", kind, "All causes", total + 5000, total + 4800])     # no sum ties
    book = workbook_from_json({"name": "book", "tabs": [{"name": "Deaths", "rows": rows}]})
    stated = Catalog.from_model(compile_workbook(book, groups={"Deaths": {2: {"United States": 1.0}}}))
    plain = Catalog.from_model(compile_workbook(book))
    assert stated.tables[0].stated_mask.bit_count() == 6 and not plain.tables[0].stated_mask
    question = ("Did the observed all-cause mortality in Alabama exceed the upper bound threshold for the week ending May 13, 2017, "
                "under the predicted weighted model?")
    bodies = []
    for catalog in (stated, plain):
        record = reading_record(question, _stock_reading(question, catalog), catalog)
        bodies.append(json.dumps({"state": record.state, "questions": record.questions}, sort_keys=True, default=str))
    assert bodies[0] == bodies[1], json.loads(bodies[0])["questions"].get("line")
    # a question naming the stated value: the value is still offered as a condition's value, the request the table
    # with no summary makes (the Accuracy review: a stated value stands on stated lines alone, so it must stay among
    # its key column's candidate values, not only be honoured in the masks)
    question = ("What was the observed all-cause mortality in the United States for the week ending May 13, 2017, under "
                "the predicted weighted model?")
    offered = []
    for catalog in (stated, plain):
        record = reading_record(question, _stock_reading(question, catalog), catalog)
        offered.append(json.dumps({"state": record.state, "questions": record.questions}, sort_keys=True, default=str))
        assert "State = 'United States'" in record.questions["value"]["criteria"].values(), record.questions["value"]["criteria"]
    assert offered[0] == offered[1]


def test_a_figure_asked_by_its_sign_compares_with_zero() -> None:
    """Fresh dev's second round, 2026-11-29: "how many rows have a negative projected average annual percent change"
    counted the lines whose cell is "-0.2", and "did state 2 experience an overall net job loss in 1978" checked the
    total above 0: neither question states a number, so no comparison with zero was built (FD-0229, FD-0190; both
    answered with no warning, both right by a written query). The order call asks which side of zero the question asks
    about; zero joins the reading as its stated number under that comparison, and only where the API holds a sign
    likelier than neither."""
    from engine.program.closed import SIGN_QUESTION, order_record, order_scores
    from engine.program.names import GT, LT, SLOT_COMPARISON
    asked = order_record("how many rows have a negative change")[1]["figure_sign"]
    assert asked["instructions"] == SIGN_QUESTION and set(asked["criteria"]) == {"s00", "s01", NONE}
    zero, below, above = coordinate(SLOT_NUMBER, "0"), coordinate(SLOT_COMPARISON, LT), coordinate(SLOT_COMPARISON, GT)
    read = order_scores({}, {"figure_sign": {"s00": 0.9, "s01": 0.02, NONE: 0.05}})
    assert read[zero] > 0 and read[below] == read[zero] and above not in read, read
    assert order_scores({}, {"figure_sign": {"s00": 0.1, "s01": 0.1, NONE: 0.8}}) == {}, "no sign likelier than neither"
    assert order_scores({}, {"figure_sign": {"s01": 0.9, NONE: 0.05}})[above] > 0
    held = order_scores({zero: 99.0, below: -3.0}, {"figure_sign": {"s00": 0.9, NONE: 0.05}})
    assert held[zero] == 99.0 and held[below] > 0, "a score the reading holds higher stays; a lower one is raised"


def test_the_order_call_reads_an_order_stated_for_ties():
    """"If you find a tie then keep the highest IDs": the tie call asks whether the question states an order for the
    items its ranking ties, and one likelier than none joins the reading as tie:up or tie:down, which every ranking the
    decoder builds then breaks its ties by (DataBench dev 061_Disneyland/16, 2026-12-13); none states no order. It is a
    call of its own: the order call's body is the same as before it was asked."""
    from engine.program.closed import TIE_QUESTION, order_record, order_scores, tie_record
    from engine.program.decoder import _tie_broken
    from engine.program.language import Col, Rank
    from engine.program.names import ENTITY_LINE, HIGHEST
    asked = tie_record("What are the highest 5 review IDs in terms of rating? If you find a tie then keep the highest IDs.")[1]["tie_rule"]
    assert "tie_rule" not in order_record("What are the highest 5 review IDs in terms of rating?")[1]
    assert asked["instructions"] == TIE_QUESTION and set(asked["criteria"]) == {"t00", "t01", NONE}
    assert order_scores({}, {"tie_rule": {"t01": 0.9, "t00": 0.02, NONE: 0.05}}) == {"tie:down": order_scores({}, {"tie_rule": {"t01": 0.9, NONE: 0.05}})["tie:down"]}
    assert order_scores({}, {"tie_rule": {"t00": 0.1, "t01": 0.1, NONE: 0.8}}) == {}, "no order likelier than none"
    rank = Rank(ENTITY_LINE, "t0", HIGHEST, (), Col("t0", 2), (Col("t0", 0),), count=5)
    assert _tie_broken(rank, "down").tie == "down" and _tie_broken(None, "down") is None


def test_a_fall_asked_by_its_size_and_a_figure_asked_as_times_another() -> None:
    """HiTab's dev find sample, 2026-12-04: "by what percentage did the number of data entry clerks decline between
    1996 and 2016" on a table that writes the change as -59 was answered -59 (ten such questions, none right; the
    reading stated by its size was listed for seven, at places 8 to 32), and "what is the times that women are more
    likely to have ms than men" with the difference of the two rates. The order call asks whether the question names a
    fall and asks how large it is, and whether it asks how many times one figure is another; each joins the reading
    only where the API holds it likelier than not, and never lowers a score the reading holds higher. Where the size
    joins, the cell as the sheet writes it is not listed: every program of one number is stated by its size."""
    from engine.program.closed import RATIO_QUESTION, SIZE_QUESTION, order_record, order_scores
    from engine.program.decoder import Decoder
    from engine.program.language import Agg, Col, Equals, Show
    from engine.program.names import OVER, SLOT_CALC_OP, SLOT_SIZE, STATED_BY_SIZE, SUM
    from engine.program.scoring import Reading
    asked = order_record("by what percentage did the number of data entry clerks decline")[1]
    assert asked["figure_size"]["instructions"] == SIZE_QUESTION and set(asked["figure_size"]["criteria"]) == {"z00", NONE}
    assert asked["figure_ratio"]["instructions"] == RATIO_QUESTION and set(asked["figure_ratio"]["criteria"]) == {"q00", NONE}
    size, over = coordinate(SLOT_SIZE, STATED_BY_SIZE), coordinate(SLOT_CALC_OP, OVER)
    read = order_scores({}, {"figure_size": {"z00": 0.9, NONE: 0.05}, "figure_ratio": {"q00": 0.02, NONE: 0.97}})
    assert read[size] > 0 and over not in read, read
    read = order_scores({over: -6.0}, {"figure_size": {"z00": 0.01, NONE: 0.98}, "figure_ratio": {"q00": 0.9, NONE: 0.05}})
    assert read[over] > 0 and size not in read, read
    assert order_scores({size: 99.0, over: 99.0}, {"figure_size": {"z00": 0.9, NONE: 0.05}, "figure_ratio": {"q00": 0.9, NONE: 0.05}}) == {size: 99.0, over: 99.0}
    # the size read: the cell as the sheet writes it outranked the total stated by its size; with the size read, the
    # total is first and the cell is stated by its size in its place
    grid = [["Occupation", "Percent change"], ["data entry clerks", -59.0], ["sewing machine operators", -73.0], ["nurses", 12.0]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "w", "tabs": [{"name": "t", "rows": grid}]})))
    table = catalog.tables[0]
    where = (Equals(Col(table.id, 0), "data entry clerks"),)
    signed, sized = Show(table.id, (Col(table.id, 1),), where), Agg(SUM, Col(table.id, 1), table.id, where, magnitude=True)
    from engine.program.language import coordinates
    base = {name: 1.0 for program in (signed, sized) for name in coordinates(program, catalog.column_kind) if name != size}

    def listed(scores):
        return [item.program for item in Decoder(catalog).decode(Reading(scores), k=50).programs]
    before = listed({**base, size: -2.0})
    after = listed(order_scores({**base, size: -2.0}, {"figure_size": {"z00": 0.9, NONE: 0.05}}))
    assert before.index(sized) > before.index(signed), before[:4]
    assert signed not in after and after[0] == sized and Show(table.id, (Col(table.id, 1),), where, magnitude=True) in after, after[:4]


def test_a_figure_asked_rounded_or_in_a_unit_is_stated_so() -> None:
    """Fresh dev's second round, 2026-11-29: "the average propane rack price, rounded to two decimal places" was
    answered 1.63545888594164456233 and "the average daily total public debt, in trillions of dollars rounded to two
    decimal places" 4241235792784.94: the figures were right and not stated as asked (seven questions ask a rounding;
    two were right, all seven by a written query). The order call asks how many decimal places and whether billions or
    trillions; where the API holds one likelier than none the reading scores places:<n> and unit:<power>, and the
    decoder states its one-number programs so, first."""
    from engine.program.closed import PLACES_QUESTION, UNIT_QUESTION, order_record, order_scores
    from engine.program.decoder import Decoder
    from engine.program.language import Agg, Col, Stated, coordinates
    from engine.program.names import AVG, SLOT_PLACES, SLOT_UNIT
    from engine.program.scoring import Reading
    asked = order_record("the average price, rounded to two decimal places")[1]
    assert asked["answer_places"]["instructions"] == PLACES_QUESTION and asked["answer_unit"]["instructions"] == UNIT_QUESTION
    assert set(asked["answer_places"]["criteria"]) == {"p00", "p01", "p02", "p03", "p04", "p11", "p12", "p13", "p14", "p15", "p16", NONE} and set(asked["answer_unit"]["criteria"]) == {"u09", "u12", NONE}
    read = order_scores({}, {"answer_places": {"p02": 0.9, NONE: 0.05}, "answer_unit": {"u12": 0.8, NONE: 0.1}})
    assert read[coordinate(SLOT_PLACES, 2)] > 0 and read[coordinate(SLOT_UNIT, 12)] > 0 and len(read) == 2, read
    assert order_scores({}, {"answer_places": {"p02": 0.1, NONE: 0.8}, "answer_unit": {"u09": 0.1, NONE: 0.8}}) == {}
    catalog = _catalog()
    table = catalog.tables[0]
    measure = next(Col(table.id, at) for at in range(len(table.columns)) if catalog.column_kind(Col(table.id, at)) == "number")
    average = Agg(AVG, measure, table.id)
    for gold in (Stated(average, places=2), Stated(average, power=12, places=2), Stated(average, power=9)):
        names = coordinates(gold, catalog.column_kind)
        assert (coordinate(SLOT_PLACES, 2) in names) == (gold.places == 2) and (coordinate(SLOT_UNIT, gold.power) in names) == bool(gold.power)
        decoded = Decoder(catalog).decode(Reading({name: 1.0 for name in names}), k=50)
        assert decoded.programs[0].program == gold, (gold, [found.program for found in decoded.programs[:3]])
    # with no such coordinate no program is stated
    plain = Decoder(catalog).decode(Reading({name: 1.0 for name in coordinates(average, catalog.column_kind)}), k=50)
    assert plain.programs[0].program == average and not any(isinstance(found.program, Stated) for found in plain.programs)


def test_the_count_question_says_when_three_or_more_values_are_named() -> None:
    """The decoder keeps every named value of a column as one condition only where the reading's count of the values
    the question names is three or more (named:many). Fresh dev FD-0344, 2026-11-30: the count question read two ("Greene
    and New York counties") and a third value that scored beside them made a set of three; messy46 ("revenue by sales
    channel") read none and was kept to three channels. FD-0314 ("across Collin, Dallas and Denton counties") reads
    three, FD-0211 (five fuel categories) four or more."""
    from engine.program.closed import named_count_scores
    from engine.program.names import MANY_NAMED, SLOT_NAMED
    many = coordinate(SLOT_NAMED, MANY_NAMED)
    assert named_count_scores({}, {"value_count": {"kc": 0.431, "kd": 0.270, NONE: 0.113, "kb": 0.112, "ka": 0.074}})[many] > 0
    assert named_count_scores({}, {"value_count": {"kd": 0.485, NONE: 0.227, "kc": 0.118, "kb": 0.098, "ka": 0.072}})[many] > 0
    for counts in ({"kb": 0.483, "kc": 0.175, NONE: 0.120, "kd": 0.111, "ka": 0.110}, {NONE: 0.954, "kd": 0.028, "ka": 0.011}, {"ka": 0.709, NONE: 0.201}):
        assert many not in named_count_scores({}, {"value_count": counts}), counts
    assert named_count_scores({"x": 1.0}, {}) == {"x": 1.0}


def test_the_second_of_a_ranking_is_one_line_or_group() -> None:
    """DataBench test, 2026-11-29: "which country has the second-highest rent" and "the second most popular category"
    were read as the two highest and answered with two lines (4 of the 32 answers given unwarned and wrong that a
    written query had right). The order call asks whether the question wants the one item at a place of a ranking
    below its top; where the API holds a place likelier than none the reading scores nth:<n>, and the decoder builds
    its ranks of one again, answering that place, first."""
    from engine.program.closed import NTH_QUESTION, order_record, order_scores
    from engine.program.decoder import Decoder
    from engine.program.language import Col, Rank, coordinates
    from engine.program.names import COUNT, ENTITY_GROUP, ENTITY_LINE, HIGHEST, SLOT_NTH
    from engine.program.scoring import Reading
    asked = order_record("which country has the second-highest rent")[1]
    assert asked["rank_place"]["instructions"] == NTH_QUESTION and set(asked["rank_place"]["criteria"]) == {"n02", "n03", "n04", "n05", NONE}
    read = order_scores({}, {"rank_place": {"n02": 0.9, NONE: 0.05}})
    assert read[coordinate(SLOT_NTH, 2)] > 0 and len(read) == 1, read
    assert order_scores({}, {"rank_place": {"n02": 0.1, NONE: 0.8}}) == {}
    catalog = _catalog()
    table = catalog.tables[0]
    columns = [Col(table.id, at) for at in range(len(table.columns))]
    measure = next(column for column in columns if catalog.column_kind(column) == "number")
    name = next(column for column in columns if catalog.column_kind(column) != "number")
    top = Rank(ENTITY_LINE, table.id, HIGHEST, (), measure, (name,))
    for gold in (Rank(ENTITY_LINE, table.id, HIGHEST, (), measure, (name,), nth=2), Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=name, function=COUNT, nth=3)):
        names = coordinates(gold, catalog.column_kind)
        assert coordinate(SLOT_NTH, gold.nth) in names
        decoded = Decoder(catalog).decode(Reading({held: 1.0 for held in names}), k=50)
        assert decoded.programs[0].program == gold, (gold, [found.program for found in decoded.programs[:3]])
    # with no place read, no rank answers one
    plain = Decoder(catalog).decode(Reading({held: 1.0 for held in coordinates(top, catalog.column_kind)}), k=50)
    assert plain.programs[0].program == top and not any(isinstance(found.program, Rank) and found.program.nth > 1 for found in plain.programs)


def test_the_year_question_asks_for_a_comparison_not_the_year_of_the_rows() -> None:
    """Fresh dev as served, 2026-11-28: "in how many months of 2021 did deaths exceed 19,000" was read as deaths above
    2021: the year question took the year the rows belong to for a year a column is compared with, and its answer
    joins the reading as a number any comparison may take. It asks for a year compared as earlier or later, and names
    the other case as none."""
    from engine.program.closed import YEAR_QUESTION
    catalog = _catalog()
    question = "how many were built after 1988 in 2024"
    record = reading_record(question, _stock_reading(question, catalog), catalog)
    assert record.questions["stated_year"]["instructions"] == YEAR_QUESTION and record.years
    assert "earlier or later than that year" in YEAR_QUESTION and "only names the year its rows belong to" in YEAR_QUESTION


def test_an_option_names_its_column_past_the_columns_state_lists() -> None:
    """Fresh dev as served, 2026-11-29: on a monthly table of 130 columns "air carrier fatalities" was read as general
    aviation's. STATE lists a table's first MAX_COLUMNS columns, and an option for a later one read "column t0.122",
    with no header: the API chose the one air safety fatalities column it could see. Every option names its column."""
    from engine.program.closed import MAX_COLUMNS
    width = MAX_COLUMNS + 15
    head = ["Month", *[f"Series {at}" for at in range(1, width - 1)], "Air Carrier Fatalities"]
    rows = [head, *[[f"2024-{at:02d}", *[float(at * k) for k in range(1, width - 1)], float(at)] for at in range(1, 13)]]
    catalog = _catalog(rows)
    table = catalog.tables[0]
    record = reading_record("total air carrier fatalities", _stock_reading("total air carrier fatalities", catalog), catalog)
    assert len(record.state["workbook"][0]["columns"]) == MAX_COLUMNS < len(table.columns)
    last = f"{table.id}.{len(table.columns) - 1}"
    described = [text for slot in ("measure", "filter") for option, text in record.questions[slot]["criteria"].items() if record.options[slot].get(option) == f"{slot}:{last}"]
    assert described and all(text == f"column {last}: Air Carrier Fatalities" for text in described), described


def test_a_family_and_the_tabs_it_merges_hold_one_column() -> None:
    """Fresh dev as served, 2026-11-29: "between Hawaii County and Maui County, which had more patients" named both
    counties on the family of state tabs and neither firmly on the Hawaii tab, whose reading then took one county's
    line. A family's column and the same column of a tab it merges hold the same cells: the value sets read a value
    named on either as named on both, as they do across a key and the column it keys into."""
    from engine.program.answer import family_columns, prepare_catalog
    from engine.program.closed import NamedSets, value_set_scores
    head = ["County", "Patients", "Spending"]
    more = ({"name": "AK", "rows": [head, ["BETHEL", 12, 3], ["NOME", 30, 4], ["SITKA", 50, 6]]}, {"name": "AZ", "rows": [head, ["GILA", 70, 8], ["PIMA", 90, 9], ["YUMA", 40, 2]]})
    catalog = _catalog([head, ["HAWAII", 4848, 10], ["MAUI", 2444, 20], ["KAUAI", 900, 5]], name="HI", more=more)
    family = next(table for table in catalog.tables if table.kind == "family")
    pairs = family_columns(catalog)
    assert (f"{family.id}.1", "t0.0") in pairs and ("t0.0", f"{family.id}.1") in pairs and (f"{family.id}.2", "t2.1") in pairs
    assert not [pair for pair in pairs if f"{family.id}.0" in pair], "the column naming each line's tab is the family's own"
    assert pairs <= prepare_catalog(catalog).linked and not family_columns(_catalog())
    names = [(f"value:{family.id}.1=maui",), (f"value:{family.id}.1=hawaii",), ("value:t0.0=maui",), ("value:t0.0=hawaii",)]
    both = {"sae": 0.9, NONE: 0.05}     # the set of the first two values: both counties, on the family
    apart = value_set_scores({}, NamedSets(names), both)
    as_one = value_set_scores({}, NamedSets(names), both, pairs)
    assert apart["value:t0.0=hawaii"] < 0 < apart[f"value:{family.id}.1=hawaii"], apart
    assert as_one["value:t0.0=hawaii"] == as_one[f"value:{family.id}.1=hawaii"] > 0 and as_one["value:t0.0=maui"] > 0, as_one


def test_a_tables_section_is_offered_as_a_column_the_answer_may_show() -> None:
    """Fresh dev as served, 2026-11-28: "between Florida and Ohio, which state spent more" was answered "Subtotal
    (states)". The section behaves as a column an answer may show or group by, and the shown and key questions never
    offered it, so it read 0 beside columns the API had answered against. It is an option of both questions where a
    table's lines stand under headings, and reads one below every offered option where a question was asked without
    it. A line whose section is the label of the subtotal that adds it up has no such heading: a condition names that
    label ("the states under Central Region--Total"), and no answer shows it for the line ("which three states" was
    answered with "United States, total" beside each state once the option was offered)."""
    from engine.program.closed import section_scores
    from engine.program.language import SECTION, InSection
    blank = [None, None, None]
    rows = [["State", "Pilots", "Students"], blank, ["Central", None, None], ["Iowa", 10, 5], ["Kansas", 20, 10], ["Missouri", 30, 15], blank,
            ["Eastern", None, None], ["Maine", 100, 50], ["Ohio", 200, 100], ["Vermont", 300, 150], blank, ["Western", None, None], ["Utah", 1, 2], ["Idaho", 3, 4], ["Nevada", 5, 6]]
    catalog = _catalog(rows)
    table = catalog.tables[0]
    assert table.section_texts[:4] == ["Central", "Central", "Central", "Eastern"], table.section_texts
    question = "which state has the most pilots"
    record = reading_record(question, _stock_reading(question, catalog), catalog)
    name = f"{table.id}.{SECTION}"
    for slot in ("shown", "key"):
        option = next(option for option, held in record.options[slot].items() if held == f"{slot}:{name}")
        assert record.questions[slot]["criteria"][option] == f"the heading each row of {table.id} stands under ('Central', 'Eastern', 'Western')", record.questions[slot]["criteria"][option]
    assert f"measure:{name}" not in record.options.get("measure", {}).values() and f"filter:{name}" not in record.options.get("filter", {}).values()
    without = ReadingRecordWithout(record, name)
    scores = {held: 1.5 for held in without.options["shown"].values()}
    floored = section_scores(scores, without, {"shown": {"o00": 1.0}}, catalog)
    assert floored[f"shown:{name}"] == 0.5 and f"key:{name}" not in floored, "one below every offered option, on the slot that was answered"
    assert section_scores(scores, record, {"shown": {"o00": 1.0}}, catalog) == scores, "offered: the API's own term stands"
    summed = _catalog([["Region and state", "Pilots", "Students"], ["Central Region--Total", 60, 30], ["Iowa", 10, 5], ["Kansas", 20, 10], ["Missouri", 30, 15],
                       ["Eastern Region--Total", 600, 300], ["Maine", 100, 50], ["Ohio", 200, 100], ["Vermont", 300, 150]])
    under = summed.tables[0]
    assert not any(under.section_texts) and all(path for path, data in zip(under.section_paths, under.is_data) if data), "a subtotal's label is its lines' condition, not their heading"
    assert bin(under.condition_mask(InSection(under.id, "central region--total"))).count("1") == 3
    summed_record = reading_record(question, _stock_reading(question, summed), summed)
    assert not [held for slot in ("shown", "key") for held in summed_record.options.get(slot, {}).values() if held.endswith(f".{SECTION}")], "no heading, no option"


def ReadingRecordWithout(record, name: str):
    """``record`` as it would be had its shown and key questions been cut before the section's option."""
    from dataclasses import replace
    options = {slot: ({option: held for option, held in mapping.items() if not held.endswith(f":{name}")} if slot in ("shown", "key") else mapping) for slot, mapping in record.options.items()}
    return replace(record, options=options)


def test_a_measure_answer_names_the_peer_sets_behind_its_columns() -> None:
    """Fresh dev as served, 2026-11-28. "Across all 50 states, what was the average collection" names the United
    States column, which totals the fifty states: naming a total names what it adds. "The average rate across ages
    1-4, 5-14 and 15-24" lists three of nine age columns one by one: together they are a peer set of their own. A
    measure answer spread thin over lookalike columns names none."""
    from engine.program.closed import ReadingRecord, peer_set_scores
    head = ["Tax", "United States", "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Washington, DC"]
    body = [["Property", 1, 2, 3, 4, 5, 9], ["Sales", 10, 20, 30, 40, 50, 7], ["Fuel", 3, 1, 4, 1, 5, 2], ["Income", 8, 6, 7, 5, 3, 1]]
    catalog = _catalog([head] + [[row[0], sum(row[1:6]), *row[1:]] for row in body])
    t = catalog.tables[0].id

    def read(probabilities: dict[int, float]) -> dict:
        options = {f"o{at:02d}": f"measure:{t}.{position}" for at, position in enumerate(range(1, 8))}
        fields = {"measure": {**{option: probabilities.get(int(name.rsplit(".", 1)[1]), 0.0) for option, name in options.items()}, NONE: 0.01}}
        scores = {name: W * (math.log(max(fields["measure"][option], 1e-4)) - math.log(1 / 8)) for option, name in options.items()}
        record = ReadingRecord({}, {}, {"measure": options}, {}, {}, {}, {}, False, ())
        out = peer_set_scores(scores, record, fields, catalog)
        return {name: round(score, 4) for name, score in out.items() if name.startswith("peers:")}, scores

    states = coordinate("peers", t, "2,3,4,5,6")
    held, scores = read({1: 0.9})
    assert held == {states: round(scores[f"measure:{t}.1"], 4)}, f"the total's own term on the columns it adds, Washington, DC not among them: {held}"
    held, _ = read({2: 0.9, 1: 0.05})
    assert held == {}, "a state is the measure, not its total"
    held, scores = read({2: 0.35, 4: 0.3, 5: 0.3})
    listed = coordinate("peers", t, "2,4,5")
    assert held == {listed: round(sum(scores[f"measure:{t}.{position}"] for position in (2, 4, 5)), 4)}, held
    assert read({2: 0.45, 4: 0.45})[0] == {}, "two named columns are row arithmetic's"
    assert read({2: 0.2, 4: 0.15, 5: 0.1})[0] == {}, "together under half the answer"
    assert read({2: 0.6, 4: 0.21, 5: 0.15})[0] == {}, "the third is read at under a third of the likeliest: two are named, not three"
    assert read({1: 0.3, 2: 0.3, 4: 0.3})[0] == {states: round(W * (math.log(0.3) - math.log(1 / 8)), 4)}, "the total among the listed: no set of peers holds it, and the total names what it adds"


def test_three_columns_a_question_adds_are_named_though_none_of_them_is_its_answer() -> None:
    """"What do the breast, lung and colorectal rates add up to for the 30 to 34 group?" (the generated sweep,
    2026-12-25) read no column at 0.68, the three rates at 0.12, 0.10 and 0.08 and every other under 0.005: together
    under half the answer, they were no set, and the question was answered with two of the three, 28.3 for 29.6. For the
    late lists the three hold most of what the answer gives to columns, and the addition the question asks is their own
    total."""
    from engine.program.closed import ReadingRecord, peer_set_scores
    from engine.program.names import AGG, CALC, PLUS, SLOT_CALC_OP, SLOT_FORM
    sites = ("All sites", "Breast", "Lung", "Colon")
    head = ["Age", *(f"{site} {figure}" for site in sites for figure in ("rate", "from", "to"))]
    catalog = _catalog([head] + [[f"{low} to {low + 4}", *(low + at * 7 % 11 for at in range(12))] for low in (30, 35, 40, 45)])
    t = catalog.tables[0].id
    options = {f"o{at:02d}": f"measure:{t}.{position}" for at, position in enumerate(range(1, 13))}

    def read(probabilities: dict[int, float], late: bool, stated: dict[str, float]) -> tuple[dict, dict]:
        fields = {"measure": {**{option: probabilities.get(int(name.rsplit(".", 1)[1]), 0.001) for option, name in options.items()}, NONE: 0.68}}
        scores = {**{name: W * (math.log(fields["measure"][option]) - math.log(1 / 13)) for option, name in options.items()}, **stated}
        out = peer_set_scores(scores, ReadingRecord({}, {}, {"measure": options}, {}, {}, {}, {}, False, ()), fields, catalog, late)
        return {name: score for name, score in out.items() if scores.get(name) != score}, scores

    three, listed = {4: 0.12, 10: 0.10, 7: 0.08}, coordinate("peers", t, "4,7,10")
    calc, plus, figure = coordinate(SLOT_FORM, CALC), coordinate(SLOT_CALC_OP, PLUS), coordinate(SLOT_FORM, AGG)
    held, scores = read(three, True, {})
    assert held == {listed: round(sum(scores[f"measure:{t}.{position}"] for position in three), 4)}, held
    assert read(three, True, {calc: 3.0, plus: 2.0, figure: -4.0})[0] == {**held, figure: 5.0}, "the addition the question asks is the set's own total"
    assert read(three, True, {calc: 3.0, plus: -2.0, figure: -4.0})[0] == held, "a difference is no addition"
    assert read(three, False, {calc: 3.0, plus: 2.0, figure: -4.0})[0] == {}, "the stock list keeps to half of the whole answer"
    assert read({4: 0.12, 10: 0.10, 7: 0.07}, True, {})[0] == {}, "the third stands under the uniform share: two are named"
    assert read({4: 0.12, 10: 0.10}, True, {calc: 3.0, plus: 2.0})[0] == {}, "two named columns are row arithmetic's"


def test_two_years_a_measure_answer_reads_name_the_run_between_them() -> None:
    """"Average annual beet sugar production from 2016/17 through 2020/21" (fresh dev FD-0438, 2026-12-01): the
    measure answer reads the two years it names, and the years between them are the run it asks. Years written as
    the two calendar years a season spans ("2016/17") are a period axis as plain years are; the run is offered at the
    sum of the two ends' terms, beside the two read as added. Two columns side by side have nothing between them, and
    two columns of no ordered axis (two states) name no run."""
    from engine.program.closed import ReadingRecord, peer_set_scores
    from engine.sheet.names import AXIS_PERIOD
    head = ["Items", "2015/16", "2016/17", "2017/18", "2018/19", "2019/20", "2020/21", "2021/22"]
    body = [["Production: beet sugar", 5, 6, 5, 4, 5, 6, 5], ["Production: cane sugar", 4, 4, 3, 4, 3, 4, 4], ["Imports", 3, 3, 2, 3, 2, 3, 2]]
    catalog = _catalog([head] + body)
    table = catalog.tables[0]
    t = table.id
    assert [(axis.kind, axis.positions) for axis in table.table.axes] == [(AXIS_PERIOD, (1, 2, 3, 4, 5, 6, 7))], table.table.axes

    def read(probabilities: dict[int, float]) -> dict:
        options = {f"o{at:02d}": f"measure:{t}.{position}" for at, position in enumerate(range(1, 8))}
        fields = {"measure": {**{option: probabilities.get(int(name.rsplit(".", 1)[1]), 0.0) for option, name in options.items()}, NONE: 0.01}}
        scores = {name: W * (math.log(max(fields["measure"][option], 1e-4)) - math.log(1 / 8)) for option, name in options.items()}
        record = ReadingRecord({}, {}, {"measure": options}, {}, {}, {}, {}, False, ())
        out = peer_set_scores(scores, record, fields, catalog)
        return {name: round(score, 4) for name, score in out.items() if name.startswith("peers:")}, scores

    held, scores = read({2: 0.45, 6: 0.4})
    run = coordinate("peers", t, "2,3,4,5,6")
    assert held == {run: round(scores[f"measure:{t}.2"] + scores[f"measure:{t}.6"], 4)}, held
    assert read({2: 0.45, 3: 0.45})[0] == {}, "side by side: nothing between them"
    assert read({2: 0.15, 6: 0.15})[0] == {}, "the run's columns under a third of the answer"
    # 2026-12-02: the answer spreads over the years it names; 2017/18 read above 2020/21 left nothing between the two
    # likeliest. The likeliest with each other listed column offers its run where the run holds a third of the answer.
    held, scores = read({2: 0.3, 3: 0.2, 6: 0.15, 4: 0.05})
    assert held.get(run) == round(scores[f"measure:{t}.2"] + scores[f"measure:{t}.6"], 4), held
    states = _catalog([["Tax", "Alabama", "Alaska", "Arizona", "Arkansas"], ["Property", 1, 2, 3, 4], ["Sales", 5, 6, 7, 8], ["Fuel", 3, 1, 4, 1]])
    assert not [axis for axis in states.tables[0].table.axes if axis.kind == AXIS_PERIOD]
    # a family of tabs holds the run on each tab it merges, the columns of the same names there (FD-0438: the run read
    # on the family, whose merged lines no tab's own line answers alone)
    from engine.program.closed import _member_runs
    tabs = [{"name": name, "rows": [head] + body} for name in ("Table24a", "Table24b")]
    both = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": tabs})))
    family = next(table for table in both.tables if table.kind == "family")
    names = [column.name for column in family.columns]
    family_run = tuple(names.index(year) for year in ("2016/17", "2017/18", "2018/19", "2019/20", "2020/21"))
    members = dict(_member_runs(both, family, family_run))
    assert len(members) == 2 and all(run_ == (2, 3, 4, 5, 6) for run_ in members.values()), members
    assert _member_runs(both, both.tables[0], (2, 3, 4)) == [], "a tab of its own is no family"


def test_the_run_between_two_ends_the_question_states() -> None:
    """"The total statewide spending on community building activities from 2020 through 2024" over a column a year
    (fresh dev FD-0647), "the sum of the very low income limits for family sizes 1 through 4" over "1 Person" to
    "8 Person" (FD-0563): the measure answer spreads thin over the columns between and reads the two ends alone, so the
    run rule above holds nothing, and only the ends' sum or difference was built. The ends the question states name the
    run: two years read one by one, a span of whole years, or two stated numbers, each end the one column of an ordered
    set whose header holds it. Its term is the ends' terms summed or the reading's own term for stating them, whichever
    is higher. Negative: ends side by side, a number no header holds, an end two columns hold."""
    from engine.program.closed import ReadingRecord, peer_set_scores
    from engine.sheet.names import AXIS_PERIOD

    def held(head: list[str], read: dict[int, float], stated: dict[str, float]) -> tuple[dict, dict]:
        catalog = _catalog([["Metric", *head], ["Community building", *range(10, 10 + len(head))], ["Health", *range(20, 20 + len(head))]])
        t = catalog.tables[0].id
        options = {f"o{at:02d}": f"measure:{t}.{position}" for at, position in enumerate(range(1, len(head) + 1))}
        fields = {"measure": {**{option: read.get(int(name.rsplit(".", 1)[1]), 0.0) for option, name in options.items()}, NONE: 0.01}}
        scores = {name: W * (math.log(max(fields["measure"][option], 1e-4)) - math.log(1 / len(head))) for option, name in options.items()}
        scores.update(stated)
        record = ReadingRecord({}, {}, {"measure": options}, {}, {}, {}, {}, False, ())
        out = peer_set_scores(scores, record, fields, catalog)
        return {name.split("=", 1)[1]: round(score, 4) for name, score in out.items() if name.startswith("peers:")}, scores

    years = [str(year) for year in range(2017, 2025)]
    assert [axis.kind for axis in _catalog([["Metric", *years], ["a", *range(8)]]).tables[0].table.axes] == [AXIS_PERIOD]
    # the measure answer reads 2024 and 2020 and spreads the rest: no third of it on the run, no peer set of the run rule
    spread = {8: 0.14, 4: 0.03, 7: 0.02, 5: 0.01, 6: 0.01}
    assert held(years, spread, {})[0] == {}, "without the ends stated, the run rule holds nothing"
    two_years = {f"{SLOT_PERIOD}:2020": 0.9, f"{SLOT_PERIOD}:2024": 0.9}
    run, scores = held(years, spread, two_years)
    t = _catalog([["Metric", *years], ["a", *range(8)]]).tables[0].id
    ends = round(scores[f"measure:{t}.4"] + scores[f"measure:{t}.8"], 4)
    assert run == {"4,5,6,7,8": round(max(ends, 1.8), 4)}, run
    span = {f"{SLOT_PERIOD}:2018-01-01..2022-12-31": 4.7}
    assert held(years, spread, span)[0] == {"2,3,4,5,6": 4.7}, "a span of whole years read as one: its first and last years"
    # contrast: the measure answer reads both ends well, and their sum is the term
    run, scores = held(years, {4: 0.45, 8: 0.45}, two_years)
    assert run == {"4,5,6,7,8": round(scores[f"measure:{t}.4"] + scores[f"measure:{t}.8"], 4)}, run
    sizes = [f"{size} Person" for size in range(1, 9)]
    four = {f"{SLOT_NUMBER}:1": 0.3, f"{SLOT_NUMBER}:4": 0.3}
    assert held(sizes, {4: 0.08, 3: 0.07, 1: 0.03, 2: 0.02, 5: 0.3, 6: 0.3}, four)[0] == {"1,2,3,4": 0.6}, "the stated numbers' own term"
    # negatives
    assert held(years, spread, {f"{SLOT_PERIOD}:2020": 0.9, f"{SLOT_PERIOD}:2021": 0.9})[0] == {}, "side by side: nothing between them"
    assert held(sizes, spread, {f"{SLOT_NUMBER}:1": 0.3, f"{SLOT_NUMBER}:40": 0.3})[0] == {}, "no header holds 40"
    quarters = [f"{year} Q{quarter}" for year in (2020, 2021, 2022) for quarter in (1, 2)]
    assert held(quarters, {1: 0.2}, {f"{SLOT_PERIOD}:2020": 0.9, f"{SLOT_PERIOD}:2022": 0.9})[0] == {}, "2020 heads two columns: no one end"
    # the pairs and their terms, in order: a span first, then the two years read one by one, then the two numbers
    from engine.program.closed import stated_ends
    assert stated_ends({**span, **two_years, f"{SLOT_PERIOD}:2019": 0.2, **four, f"{SLOT_NUMBER}:9": -1.0}) == {(2018.0, 2022.0): 4.7, (2020.0, 2024.0): 1.8, (1.0, 4.0): 0.6}


def test_fused_reading_reads_the_api_against_the_uniform_share_and_values_against_none() -> None:
    catalog = _catalog()
    question = "total amount for East in 2024"
    named = _stock_reading(question, catalog)
    record = reading_record(question, named, catalog)
    transport = FakeTransport(_reading_rule)
    fields = _with_transport(transport, lambda: llm.decide(record.state, record.questions)).fields
    fused = fused_reading(named, record, fields)
    form = fields["form"]
    agg = record.options["form"][_option(record.questions["form"], "agg")]
    assert abs(fused.reading.scores[agg] - W * (math.log(form[_option(record.questions["form"], "agg")]) - math.log(1 / len(form)))) < 1e-9
    east = record.options["value"][_option(record.questions["value"], "'East'")]
    assert fused.reading.scores[east] > 0, "the named value is likelier than none"
    others = [name for option, name in record.options["value"].items() if name != east]
    assert all(fused.reading.scores[name] < 0 for name in others), "every other value is below none"
    assert fused.reading.scores[coordinate(SLOT_ROW_OP, PERCENT_OP)] < 0, "no percent: the API read none"
    assert not any(name in fused.reading.scores and name not in named.reading.scores for name in record.numbers.values()), "no number joins below none"
    assert fused.read.closed["aggregate"]["sum"] > 0.5 and fused.expected == "number"


def test_value_sets_ask_about_the_likeliest_values() -> None:
    catalog = _catalog()
    question = "total amount for East or West"
    named = _stock_reading(question, catalog)
    record = reading_record(question, named, catalog)
    east, west = _option(record.questions["value"], "'East'"), _option(record.questions["value"], "'West'")
    fields = {"value": {east: 0.45, west: 0.4, NONE: 0.15}}
    set_question, asked = value_set_question(record, fields)
    names = asked.names
    assert names == ((record.options["value"][east],), (record.options["value"][west],)) and asked.sets == ((0,), (1,), (0, 1))
    assert list(set_question["criteria"]) == ["saa", "sab", "sac", NONE] and set_question["criteria"]["sac"] == "Region = 'East' and Region = 'West'"
    fused = fused_reading(named, record, fields, asked, {"saa": 0.05, "sab": 0.05, "sac": 0.85, NONE: 0.05})
    assert fused.reading.scores[names[0][0]] > 0 and fused.reading.scores[names[1][0]] > 0


def test_a_value_on_tables_of_one_column_name_is_one_value() -> None:
    """Fresh dev, 2026-12-25: "did Texas public elementary-secondary school systems issue more long-term debt than
    California public school systems" over thirteen tables of states (FD-0111) offered "Geographic area = 'texas'" and
    "Geographic area = 'california'" thirteen times each. Nothing in an option says which table it is on, so the API's
    answer was split among them: the set question's six places held copies of the two, each below one half, and the
    question was answered of the lines under "United States". Options that read alike are one value, on every table that
    holds it. The same text in columns of two names stays two (contrastive), and one table is asked as it was (negative)."""
    states = lambda name, times: {"name": name, "rows": [["Geographic area", name], ["Texas", 5 * times], ["California", 3 * times], ["Ohio", 2 * times]]}     # noqa: E731
    catalog = _catalog([["Geographic area", "Revenue"], ["Texas", 50], ["California", 30], ["Ohio", 20]], name="Revenue",
                       more=(states("Spending", 2), states("Debt", 3), states("Pupils", 4), {"name": "Offices", "rows": [["Office", "Head"], ["Texas", "Ann"], ["Boise", "Bo"]]}))
    question = "did Texas issue more debt than California?"
    named = _stock_reading(question, catalog)
    record = reading_record(question, named, catalog)
    mapping, criteria = record.options["value"], record.questions["value"]["criteria"]
    texas = [option for option, name in mapping.items() if name.endswith("=texas") and "Geographic" in criteria[option]]
    california = [option for option, name in mapping.items() if name.endswith("=california")]
    office = [option for option, name in mapping.items() if name.endswith("=texas") and "Office" in criteria[option]]
    assert len(texas) == len(california) >= 4 and len(office) == 1, criteria
    fields = {"value": {**{option: 0.11 for option in texas}, **{option: 0.09 for option in california}, office[0]: 0.05, NONE: 0.05}}
    set_question, asked = value_set_question(record, fields)
    names = asked.names
    assert [len(held) for held in names] == [len(texas), len(california), 1] and len(set_question["criteria"]) == 2 ** 3, (names, set_question["criteria"])
    both = next(option for option, text in set_question["criteria"].items() if "'Texas'" in text.title() and "'California'" in text.title() and "Office" not in text)
    fused = fused_reading(named, record, fields, asked, {both: 0.9, NONE: 0.02})
    assert all(fused.reading.scores[mapping[option]] > 0 for option in (*texas, *california)) and fused.reading.scores[mapping[office[0]]] < 0
    alone = _catalog()
    record = reading_record("total amount for East or West", _stock_reading("total amount for East or West", alone), alone)
    assert all(len(held) == 1 for held in value_set_question(record, {"value": {option: 0.1 for option in record.options["value"]}})[1].names)


def test_a_question_naming_five_values_reads_them_as_one_set() -> None:
    """Fresh dev as the sidebar sends it, 2026-12-14: "net generation from fossil fuel sources (coal, petroleum liquids,
    petroleum coke, natural gas, and other fossil gas) ... in 2025" (FD-0209) and "sum of positive 2024 price changes
    across beef and veal, pork, other meats, poultry, and fish and seafood" (FD-0551) name five values of one column.
    The set question offered the sets of the value question's four likeliest values, and the decoder kept at most four
    as one condition, so the set read left one or two of them out. The set question offers every set of up to the
    decoder's NAMED_VALUES_MOST values, and where the count reads three or more the decoder keeps all of them as one
    condition."""
    from engine.program.language import OneOf, Agg, Col
    from engine.program.names import MANY_NAMED, SLOT_NAMED, SUM
    from engine.program.execute import run
    from engine.program.scoring import Reading
    rows = [["Fuel", "Amount"], ["Coal", 10.0], ["Natural Gas", 20.0], ["Other Fossil Gas", 1.0], ["Petroleum Coke", 2.0],
            ["Petroleum Liquids", 3.0], ["Nuclear", 40.0], ["Wind", 50.0]]
    catalog = _catalog(rows)
    question = "total amount from coal, petroleum liquids, petroleum coke, natural gas, and other fossil gas"
    named = _stock_reading(question, catalog)
    record = reading_record(question, named, catalog)
    fuels = ["Coal", "Natural Gas", "Other Fossil Gas", "Petroleum Coke", "Petroleum Liquids"]
    keys = [_option(record.questions["value"], f"'{fuel}'") for fuel in fuels]
    assert None not in keys, keys
    fields = {"value": {**{key: 0.19 for key in keys}, NONE: 0.05}}
    set_question, asked = value_set_question(record, fields)
    names = asked.names
    assert len(names) == 5 and len(set_question["criteria"]) == 2 ** 5, (len(names), len(set_question["criteria"]))
    every = next(option for option, text in set_question["criteria"].items() if all(f"'{fuel}'" in text for fuel in fuels))
    fused = fused_reading(named, record, fields, asked, {**{option: 0.0 for option in set_question["criteria"]}, every: 0.95, NONE: 0.05})
    assert all(fused.reading.scores[name] > 0 for name, in names)
    table = catalog.tables[0]
    five = Agg(SUM, Col(table.id, 1), table.id, (OneOf(Col(table.id, 0), ("coal", "natural gas", "other fossil gas", "petroleum coke", "petroleum liquids")),))
    many = Reading({**fused.reading.scores, coordinate(SLOT_NAMED, MANY_NAMED): 1.0})
    listed = [item.program for item in Decoder(catalog).decode(many, k=300).programs]
    assert five in listed, [program for program in listed if "OneOf" in repr(program)][:3]
    assert float(run(five, RequestTables(catalog)).rows[0][0]) == 36.0


def test_the_reading_and_the_choice_read_a_small_workbook_whole() -> None:
    """The choice saw each column's header and three example cells, so two readings whose answers only the lines tell
    apart ("which game had the greatest score difference", a line under one heading or another) read alike to it. A
    workbook whose tables hold at most WHOLE_CELLS cells together is shown to the choice line by line, each line with the
    headings it stands under where the sheet prints any (the reading call keeps its examples); a larger one keeps its
    examples only and is asked as before."""
    from engine.program.closed import CHOICE_INSTRUCTION, CHOICE_INSTRUCTION_WHOLE, WHOLE_CELLS, whole_tables
    small = Catalog.from_model(compile_workbook(workbook_from_json({"name": "b", "tabs": [{"name": "Games", "rows": [["Game", "Score", "Note"], ["A", "3-1", None], ["B", "7-0", "away"]]}]})))
    state, questions = choice_record(small, "which game had the greatest score difference", [("r", [("B",)])])
    assert state["lines"] == {small.tables[0].id: [["A", "3-1", ""], ["B", "7-0", "away"]]} and "lines" not in sheet_state(small, "q"), "a blank cell reads empty"
    assert questions["reading"]["instructions"] == CHOICE_INSTRUCTION_WHOLE != CHOICE_INSTRUCTION
    banded = Catalog.from_model(compile_workbook(workbook_from_json({"name": "b", "tabs": [{"name": "Rates", "rows": [
        ["Group", "Rate"], ["Age", None], ["15 to 24", 12.5], ["25 to 44", 9.0], ["Sex", None], ["Men", 10.0], ["Women", 11.0]]}]})))
    lines, table = whole_tables(banded)[banded.tables[0].id], banded.tables[0]
    sectioned = any(line.section for line in table.lines)
    assert len(lines) == len(table.lines) and all(isinstance(entry, dict) == sectioned for entry in lines), lines
    record = reading_record("which game had the greatest score difference", _stock_reading("which game had the greatest score difference", small), small)
    assert record.state["lines"] == state["lines"], "the reading is shown the lines the choice is shown"
    wide = [["Key"] + [f"c{at}" for at in range(30)]] + [[f"k{line}"] + [line] * 30 for line in range(WHOLE_CELLS // 31 + 2)]
    large = Catalog.from_model(compile_workbook(workbook_from_json({"name": "b", "tabs": [{"name": "Big", "rows": wide}]})))
    state, questions = choice_record(large, "q", [("r", [(1,)])])
    assert "lines" not in state and questions["reading"]["instructions"] == CHOICE_INSTRUCTION, "a larger workbook keeps its examples, and the choice is asked as before"
    two = Catalog.from_model(compile_workbook(workbook_from_json({"name": "b", "tabs": [{"name": "Big", "rows": wide}, {"name": "Games", "rows": [["Game", "Score"], ["A", "3-1"], ["B", "7-0"]]}]})))
    assert whole_tables(two) == {}, "the cells are counted over the workbook: it is shown whole or by its examples"


def test_a_sheet_only_its_cells_parts_take_past_the_limit_is_held_whole() -> None:
    """A table of the sweep, 2026-12-25: fifty states with two senators each, "Ann Lee (A) 2013", was shown to the holding
    call line by line until the names, parties and years were columns too, which took it past WHOLE_CELLS; as lists of
    values, the votes of a state that held no election, "(X)", were held to be there. It is shown in the columns it
    writes, whose cells show their parts (closed.held_sheet); the reading and the choice are shown what they were.
    Contrastive: a sheet too large without its parts is shown no line. Negative: one small enough with them is shown
    them."""
    from engine.program.closed import WHOLE_CELLS, held_sheet, whole_tables
    names, wide = ("Ann Lee", "Bo Day", "Cy Orr", "Di Poe"), WHOLE_CELLS // 4
    def catalog(lines):
        return _catalog([["Shop", "Votes", "Officer", "Deputy"], *([f"Shop {at}", 100 + at, f"{names[at % 4]} (A) {2010 + at % 7}", f"{names[at % 3]} (B) {2011 + at % 5}"] for at in range(lines))])
    fits, large, small = catalog(wide), catalog(wide + 1), catalog(9)
    assert len(fits.tables[0].columns) > 4 and whole_tables(fits) == {} and [len(line) for line in held_sheet(fits)[0]["lines"]] == [4] * wide
    assert held_sheet(fits)[0]["lines"][0] == ["Shop 0", "100", "Ann Lee (A) 2010", "Ann Lee (B) 2011"] and len(held_sheet(fits)[0]["columns"]) == len(fits.tables[0].columns)
    assert "lines" not in choice_record(fits, "q", [("r", [(1,)])])[0]
    assert "lines" not in held_sheet(large)[0] and any("values" in column for column in held_sheet(large)[0]["columns"])
    assert {len(line) for line in held_sheet(small)[0]["lines"]} == {len(small.tables[0].columns)}


def test_a_workbook_too_large_to_show_whole_is_shown_in_the_columns_its_readings_read() -> None:
    """A government table of thirty columns holds too many cells to show whole, so the choice saw its examples only and
    two readings whose answers only the lines tell apart (the records' total or the total line's figure) read alike to
    it. Its lines are shown in the columns the options read and the table's first, each column by its id and header;
    where those lines are still too many, the choice keeps the examples only, as with no programs."""
    from engine.program.closed import CHOICE_INSTRUCTION, CHOICE_INSTRUCTION_READ, WHOLE_CELLS, read_tables
    from engine.program.language import Agg, Col
    from engine.program.names import COUNT, SUM
    count = WHOLE_CELLS // 31 + 2
    wide = [["Key"] + [f"c{at}" for at in range(30)]] + [[f"k{line}"] + [line + at for at in range(30)] for line in range(count)]
    large = Catalog.from_model(compile_workbook(workbook_from_json({"name": "b", "tabs": [{"name": "Big", "rows": wide}]})))
    table = large.tables[0]
    total, counted = Agg(SUM, Col(table.id, 3), table.id), Agg(COUNT, None, table.id)
    state, questions = choice_record(large, "q", [("r", [(1,)]), ("s", [(2,)])], None, [total, counted])
    shown = state["lines"][table.id]
    assert [column["id"] for column in shown["columns"]] == [f"{table.id}.0", f"{table.id}.3"] and shown["columns"][1]["header"] == "c2", shown["columns"]
    assert len(shown["lines"]) == len(table.lines) and shown["lines"][1] == [table.written[0][1], table.written[3][1]], shown["lines"][:2]
    assert questions["reading"]["instructions"] == CHOICE_INSTRUCTION_READ != CHOICE_INSTRUCTION
    assert read_tables(large, [counted]) == {table.id: {"columns": [{"id": f"{table.id}.0", "header": "Key"}], "lines": [[row[0]] for row in wide[1:]]}}, \
        "a reading that names no column shows its table in the first"
    every = [Agg(SUM, Col(table.id, at), table.id) for at in range(1, 31)]
    state, questions = choice_record(large, "q", [("r", [(1,)])], None, every)
    assert "lines" not in state and questions["reading"]["instructions"] == CHOICE_INSTRUCTION, "too many cells even in the columns read: the examples only"
    assert "lines" not in choice_record(large, "q", [("r", [(1,)])])[0], "no programs, no lines"


def test_a_stamps_time_is_shown_where_a_listed_reading_reads_it() -> None:
    """A record showed a cell that writes a day and a time by its day alone, so the choice could check no answer about the
    hour against the lines: "How many responses came in before 9 am?" gave its right answer 0.07 and none of them 0.91,
    and the holding call read the sheet as holding no such time (2026-12-25). The holding call is shown the times of
    every column that writes some; the choice those a listed reading reads, and is asked as before beside readings of the
    day alone; the reading call is shown the days, as before."""
    from engine.program.closed import CHOICE_INSTRUCTION_READ, WHOLE_CELLS, held_sheet, whole_tables
    from engine.program.language import DateOf, InHours, InPeriod, Rank, period_from_name
    from engine.program.names import ENTITY_GROUP, ENTITY_LINE, GRAIN_HOUR, HIGHEST
    rows = [["Sent", "Name", "Due"], ["2026-05-04T08:12:00.000", "Ada", "2026-05-20"], ["2026-05-06T17:40:00.000", "Bela", "2026-05-21"],
            ["n/a", "Cleo", "2026-05-22"], ["2026-05-07", "Dora", "2026-05-23"], ["2026-05-05T09:05:00.000", "Edo", "2026-05-24"]]
    catalog = _catalog(rows, name="Responses")
    table, listed = catalog.tables[0], [("r", [(1,)])]
    sent, name = Col(table.id, 0), Col(table.id, 1)
    timed = ["2026-05-04 08:12", "2026-05-06 17:40", "n/a", "2026-05-07", "2026-05-05 09:05"]
    before = choice_record(catalog, "how many came before 9 am", listed)[0]
    assert [line[0] for line in before["lines"][table.id]] == ["2026-05-04", "2026-05-06", "n/a", "2026-05-07", "2026-05-05"]
    for program in (Agg(COUNT, None, table.id, (InHours(sent, end=9),)), Rank(ENTITY_LINE, table.id, HIGHEST, (), DateOf(sent, timed=True), shown=(name,)),
                    Rank(ENTITY_GROUP, table.id, HIGHEST, (), None, key=sent, function=COUNT, grain=GRAIN_HOUR)):
        state = choice_record(catalog, "how many came before 9 am", listed, None, [program])[0]
        assert [line[0] for line in state["lines"][table.id]] == timed, "a cell that holds no day, and a day with no time, stand as written"
        assert [line[1:] for line in state["lines"][table.id]] == [line[1:] for line in before["lines"][table.id]]
        assert state["workbook"][0]["columns"][0]["examples"] == timed[:3] and state["workbook"][0]["columns"][2] == before["workbook"][0]["columns"][2]
    for program in (Agg(COUNT, None, table.id, (InPeriod(sent, period_from_name("2026-05-04")),)), Rank(ENTITY_LINE, table.id, HIGHEST, (), DateOf(sent), shown=(name,)), Agg(COUNT, None, table.id)):
        assert choice_record(catalog, "how many came before 9 am", listed, None, [program])[0] == before, "no listed reading reads the time: asked as before"
    assert whole_tables(catalog) == before["lines"], "and the reading call is shown the days"
    held = held_sheet(catalog)[0]
    assert [line[0] for line in held["lines"]] == timed and (held["columns"][0]["from"], held["columns"][0]["to"]) == ("2026-05-04 08:12", "2026-05-07"), held
    assert (held["columns"][2]["from"], held["columns"][2]["to"]) == ("2026-05-20", "2026-05-24")
    midnight = [[row[0].replace("T08:12", "T00:00").replace("T17:40", "T00:00").replace("T09:05", "T00:00"), *row[1:]] for row in rows]
    assert [line[0] for line in held_sheet(_catalog(midnight))[0]["lines"]] == [line[0] for line in before["lines"][table.id]], "a column whose every time is midnight writes none"
    many = [["Sent", *(f"c{at}" for at in range(30))]] + [[f"2026-05-{1 + line % 28:02d}T08:{line % 60:02d}:00.000", *range(30)] for line in range(WHOLE_CELLS // 31 + 2)]
    large = _catalog(many)
    state, questions = choice_record(large, "q", listed, None, [Agg(COUNT, None, large.tables[0].id, (InHours(Col(large.tables[0].id, 0), end=9),))])
    assert questions["reading"]["instructions"] == CHOICE_INSTRUCTION_READ and state["lines"][large.tables[0].id]["lines"][1] == ["2026-05-02 08:01"], "a sheet too large to show whole, too"


def test_choice_record_lists_each_candidate_with_its_answer_and_none() -> None:
    catalog = _catalog()
    listed = [(f"reading {at}", [(at, "x")] * (at + 1)) for at in range(CHOOSE_K + 5)]
    state, questions = choice_record(catalog, "q", listed)
    criteria = questions["reading"]["criteria"]
    from engine.program.closed import whole_tables
    whole = whole_tables(catalog)
    assert state == ({**sheet_state(catalog, "q"), "lines": whole} if whole else sheet_state(catalog, "q")) and len(criteria) == CHOOSE_K + 1 and criteria[NONE] == CHOICE_NONE
    assert criteria["r00"] == "reading 0 -> answer: 0, x" and criteria["r04"] == f"reading 4 -> answer: {preview([(4, 'x')] * 5)}"
    assert preview([(4, "x")] * 5) == "4, x | 4, x | 4, x (and 2 more rows)"


def test_the_request_body_is_sorted_and_hashable() -> None:
    """The body is one byte string per record: sorted keys, STATE as its JSON text; a replay finds it by its hash."""
    payload = llm.decisions_payload({"question": "q", "workbook": []}, {"b": {"instructions": "i", "criteria": {"y": "1", "x": "2"}}, "a": {"instructions": "j", "criteria": {"x": "1", "none": "n"}}})
    body = json.loads(payload)
    assert list(body) == ["input", "model", "questions"] and list(body["questions"]) == ["a", "b"] and list(body["questions"]["b"]["criteria"]) == ["x", "y"]
    assert body["input"] == 'STATE:\n{"question": "q", "workbook": []}' and llm.decision_hash(payload) == hashlib.sha256(payload).hexdigest()



def test_said_spans_are_the_questions_own_words() -> None:
    """Spans of one to three words as written, each distinct (folded) span once, in the order it first stands; the
    said call's STATE is the question alone and both questions offer the same spans."""
    assert said_spans("More or less? more") == ["More", "or", "less", "More or", "or less", "less more", "More or less", "or less more"]
    state, questions, words = said_record("is it more or less")
    assert state == {"question": "is it more or less"} and list(questions) == ["said_above", "said_below"]
    assert questions["said_above"]["criteria"] == {**words, NONE: "none"} == questions["said_below"]["criteria"] and words["w000"] == "is"
    assert said_record("?!") == ({}, {}, {}) and len(said_spans(" ".join(f"w{i}" for i in range(200)))) == SAID_OPTIONS_MOST


def test_said_words_join_the_reading_only_above_none() -> None:
    _, _, words = said_record("is it more or less")
    more, less = (key for key, span in words.items() if span in ("more", "less"))
    fields = {"said_above": {more: 0.7, NONE: 0.2, less: 0.1}, "said_below": {less: 0.05, NONE: 0.9, more: 0.05}}
    scores = said_scores({}, words, fields)
    assert scores == {coordinate(SLOT_SAID, SAID_ABOVE, "more"): round(W * (math.log(0.7) - math.log(0.2)), 4)}
    held = {coordinate(SLOT_SAID, SAID_ABOVE, "more"): 9.0}
    assert said_scores(held, words, fields) == held, "a coordinate already held keeps its score"


def test_a_contained_word_reads_the_apis_term_for_it() -> None:
    """The word reader proposes that a column's cells hold any question word some cell holds, at one score for every
    word, and no reading question answers it: "which three states ... moving into Alabama" listed "y1_state_name holds
    'and'" (FD-0412), "average population across all counties" "Area holds 'the'" (FD-0466). The holds call offers the
    texts the reading proposes, the likeliest first, over the question alone; each condition on an offered text is
    capped by the API's term, lowered to it for a word the question keeps no rows by and never raised by it (raised, a
    text another condition already says outranked that reading: "florida" beside State is "FL", FD-0587), an anchored one
    too; every other coordinate keeps its score, and a reading proposing none sends no call."""
    question = "posts that mention the hashtag tbt and the word throwback"
    scores = {coordinate(SLOT_CONTAINS, "t0.1", "the"): 0.6, coordinate(SLOT_CONTAINS, "t0.1", "and"): 0.6,
              coordinate(SLOT_CONTAINS, "t0.1", "tbt"): 0.6, coordinate(SLOT_CONTAINS, "t0.2", "throwback", STARTS): 0.7,
              coordinate(SLOT_CONTAINS, "t0.2", "tbt"): 0.2, coordinate(SLOT_VALUE, "t0.1", "the"): 1.0}
    state, questions, texts = holds_record(question, scores)
    assert state == {"question": question} and list(questions) == ["holds"]
    assert list(texts.values()) == ["throwback", "and", "tbt", "the"], "the likeliest first, then by text, each once"
    assert questions["holds"]["criteria"] == {**texts, NONE: "none"}
    key = {text: key for key, text in texts.items()}
    out = holds_scores(scores, texts, {key["tbt"]: 0.6, key["throwback"]: 0.3, NONE: 0.09, key["the"]: 0.002})
    term = lambda p: round(W * (math.log(max(p, P_FLOOR)) - math.log(0.09)), 4)
    assert out[coordinate(SLOT_CONTAINS, "t0.1", "the")] == term(0.002) < 0
    assert out[coordinate(SLOT_CONTAINS, "t0.1", "and")] == term(0.0) < out[coordinate(SLOT_CONTAINS, "t0.1", "the")]
    assert term(0.6) > 0.6 and out[coordinate(SLOT_CONTAINS, "t0.1", "tbt")] == 0.6, "a term never raises a condition"
    assert out[coordinate(SLOT_CONTAINS, "t0.2", "tbt")] == 0.2
    assert term(0.3) > 0.7 and out[coordinate(SLOT_CONTAINS, "t0.2", "throwback", STARTS)] == 0.7
    assert out[coordinate(SLOT_VALUE, "t0.1", "the")] == 1.0, "a whole value is the value question's"
    assert holds_scores(scores, texts, None) == scores, "no answer: the word reader's scores"
    assert holds_record(question, {coordinate(SLOT_VALUE, "t0.1", "the"): 1.0}) == ({}, {}, {})


def test_an_either_or_is_answered_in_the_questions_words() -> None:
    """"more or less than 200": the said call reads "more" for above and "less" for below, and the check answers in them."""
    _use_fake_reader()
    prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook()))

    def rule(name, question, state):
        if name == "reading":
            return {next(option for option in question["criteria"] if option != NONE): 0.8}
        if name in ("said_above", "said_below"):
            word = "more" if name == "said_above" else "less"
            return {next(key for key, text in question["criteria"].items() if text == word): 0.8, NONE: 0.1}
        wanted = {"form": "check", "quantifier": "versus", "aggregate": "sum", "measure": "Amount", "value": "'East'", "filter": "Region"}
        if name in wanted and _option(question, wanted[name]) is not None:
            return {_option(question, wanted[name]): 0.8, NONE: 0.15} if NONE in question["criteria"] else {_option(question, wanted[name]): 0.9}
        return {NONE: 0.9} if NONE in question["criteria"] else {}
    said = _with_transport(FakeTransport(rule), lambda: answer("is the total amount for East more or less than 200", prepared, RequestTables(prepared.catalog)))
    assert said.kind == ANSWERED and said.rows == (("more",),) and said.read_as.startswith("'more' if ")

def _counting_rule(wanted, more=None):
    """A reading rule for a count: ``wanted`` favours an option by a word of its description per question, ``more``
    answers a side call's question itself ({question: callable(question) -> {option: weight}})."""
    def rule(name, question, state):
        if name == "reading":
            return {next(option for option in question["criteria"] if option != NONE): 0.8}
        if more and name in more:
            return more[name](question)
        needles = wanted.get(name)
        if needles:
            found = [(_option(question, needle), weight) for needle, weight in (needles if isinstance(needles, list) else [(needles, 0.8)])]
            if all(option is not None for option, _ in found):
                return dict(found)
        return {NONE: 0.9} if NONE in question["criteria"] else {}
    return rule


def _count_listed(question, rows, rule, name="People"):
    """(the answer, {read-as line: the count it returned}) of ``question`` over ``rows`` through the whole path: its
    listed counts of lines."""
    _use_fake_reader()
    prepared = _as_it_lies(_with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(rows, name=name))))
    said = _with_transport(FakeTransport(rule), lambda: answer(question, prepared, RequestTables(prepared.catalog)))
    # the late list where the choice was asked on it: a late form stands in it alone
    lines, held = (said.late_read_as, said.late_rows) if said.late_asked else (said.listed_read_as, said.listed_rows)
    return said, {line: rows[0][0] for line, rows in zip(lines, held) if len(rows) == 1 and len(rows[0]) == 1 and line.startswith("the number of lines on")}


PEOPLE = [["Name", "Age", "Score", "Joined", "Seen"],
          ["Ann Lee", 65.0, 250.0, "2024-01-05", "09:15"], ["Bo Ray", 61.0, 200.0, "2024-01-06", "18:00"], ["Cy Abbot", 52.0, 300.0, "2024-01-07", "18:30"],
          ["Di Moss", 59.0, 260.0, "2024-01-08", "21:05"], ["Ed Lane", 50.0, 100.0, "2024-02-10", "06:10"], ["Fay Abel", 70.0, 241.0, "2024-02-12", "17:59"],
          ["Gus Low", 49.0, 500.0, "2024-03-02", "12:00"], ["Al Hart", 60.0, 240.0, "2024-03-03", "00:06"]]


def _compared(way, asked=None):
    """The compared call's answers: each stated number under the option ``way`` names for it by a word ("word": the
    number written as a word), else none."""
    def answer(question):
        number = question["instructions"].split("the number ", 1)[1].split(".", 1)[0]
        if asked is not None:
            asked.append(number)
        needle = way.get(number)
        return {_option(question, needle): 0.9, NONE: 0.05} if needle else {NONE: 0.9}

    def worded(question):
        return {_option(question, way["word"]): 0.9, NONE: 0.05} if way.get("word") else {NONE: 0.9}
    return {**{f"compared_{at}": answer for at in range(4)}, "compared_word": worded}


# What a number says, by a word of the compared call's options.
OVER, UNDER, OR_MORE, AN_END, IN_A_CELL, HOW_MANY, A_TIME = "figure is above", "figure is below", "number or more", "one end of a range", "what a cell holds", "how many things", "a year, a date"


PRICED = [["Item", "Price", "Stock", "Listed"],
          ["Desk", 2500.0, 3.0, "2021-03-01"], ["Lamp", 1999.0, 40.0, "2000-06-01"], ["Sofa", 2001.0, 7.0, "2019-01-05"], ["Rug", 150.0, 2000.0, "2000-02-02"],
          ["Bed", 3200.0, 1.0, "2022-08-09"], ["Mat", 20.0, 12.0, "2020-10-10"], ["Bench", 2000.0, 5.0, "2018-04-04"]]


def test_a_number_that_looks_like_a_year_is_an_amount_where_the_question_compares_with_it() -> None:
    """The review of 2026-12-23 (B1) and the generated sweep: a number from 1900 to 2099 is read as a year and never as
    a number, so "how many products cost more than 2000" built no condition and counted every line, unwarned, and
    "a rank between 665 and 1929" kept one end (2,004 where 1,411 is right). The compared call asks of each such number
    too, alone as well: a bound joins as the number it is under its own comparison, a range's end as a stated number.
    Negative: where the call says the number bounds nothing (a year), no comparison with it is built."""
    reads = {"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count", "filter": "Price"}
    asked = []
    said, listed = _count_listed("how many items cost more than 2000", PRICED, _counting_rule(reads, _compared({"2000": OVER}, asked)), name="Items")
    assert asked == ["2000"], asked
    assert listed.get('the number of lines on "Items" where Price is above 2000') == 3, listed     # Desk, Sofa, Bed
    from engine.program.closed import COMPARED, compared_record, compared_scores
    year = {"period:2000": 0.9}
    state, questions, numbers = compared_record("how many items were listed in 2000", year)
    assert list(numbers.values()) == ["2000", "word"] and len(questions) == 2, (questions, numbers)
    plain = lambda out: {name: score for name, score in out.items() if not name.startswith("states:")}     # noqa: E731 (what each number says scores nothing by itself)
    held = compared_scores(year, {COMPARED + "2000": {NONE: 0.05, "c00": 0.05, "c07": 0.9}})
    assert plain(held) == year and [name for name in held if name.startswith("states:")] == ["states:2000=time"], held
    said = {COMPARED + "2000": {NONE: 0.01, "c00": 0.9}}
    bound = compared_scores({**year, "comparison:>": 1.0, "value:t0.1=2000": 3.0}, said)
    # only where the reading itself reads a comparison: the call sees the question alone, and "aged 70 and older" over
    # columns of age groups compares no cell (fresh dev FD-0536, 2026-12-23)
    assert plain(compared_scores({**year, "value:t0.1=2000": 3.0}, said)) == {**year, "value:t0.1=2000": 3.0}
    assert bound["number:2000"] > 0 and bound["bounds:2000=>"] > 0 and bound["comparison:>"] > 0 and bound["value:t0.1=2000"] < 0, bound
    assert list(compared_record("how many items are there", {})[2].values()) == ["word"], "a question with no number is asked whether it writes one as a word"
    # a number the call holds to bound no figure ("the three largest ... in 2023") joins under no comparison
    counted = {"number:3": 0.3, "period:2023": 0.9, "comparison:>": 1.0}
    assert plain(compared_scores(counted, {COMPARED + "3": {"c06": 0.9, "c00": 0.05}, COMPARED + "2023": {"c07": 0.9}})) == counted
    # a number's own comparison is its comparison at each size the magnitude call restates it in ("over 100 million")
    from engine.program.closed import magnitude_scores, MAGNITUDES
    million = next(option for option, power in MAGNITUDES.items() if power == 6)
    sized = magnitude_scores({"number:100": 0.3, "bounds:100=>": 2.0}, {million: 0.9, NONE: 0.05})
    assert sized.get("number:100000000") == 0.3 and sized.get("bounds:100000000=>") == 2.0, sized
    # a range's end joins as a stated number and no bound: the range question and decoder.ranges_stated build the range
    end = compared_scores({"number:665": 0.3, "period:1929": 0.9, "comparison:between": 1.0}, {COMPARED + "1929": {NONE: 0.01, "c04": 0.95}, COMPARED + "665": {NONE: 0.01, "c04": 0.95}})
    assert end["number:1929"] > 0 and not [name for name in end if name.startswith(("bounds:", "comparison:")) and name != "comparison:between"], end


def test_one_comparison_word_reads_two_numbers_as_two_bounds() -> None:
    """A training dataset's own columns, 2026-12-22: "how many patients over 60 have cholesterol above 240" was read as
    Age is "60" and Cholesterol above 240 (12 where 88 is right): the question's one comparison filled one condition
    (decoder._stated) and its other number was left to be a value. The compared call (closed.compared_record) reads
    each stated number's own comparison: its conditions are built under that comparison alone and score it
    (bounds:<number>=<comparison>), the number as a cell's value falls, and two conditions so compared may share one
    comparison word (decoder._lent). The generated sweep, 2026-12-23: "a trip distance above 1.59 and a fare amount
    below 12.1" was read as the lines whose fare is 12.1 and distance 1.59 (29 where 5,562 is right; 5 of 8 such
    questions), and on a sheet of 59 columns a comparison of two columns took the words. Negative: one number makes no
    second bound, and a condition with no stated number lends no word: a comparison of two columns uses it up, as a
    named value's does (WikiTableQuestions dev nt-12960 and fresh dev FD-0141, FD-0211 lost their answers to the
    conditions a looser rule added, 2026-12-23)."""
    from engine.program.decoder import _lent, _stated
    from engine.program.index import Atom
    from engine.program.language import Col, Compare, CompareColumns, condition_coordinates
    atom = lambda condition: Atom(condition, condition.column.position if hasattr(condition, "column") else 0, condition_coordinates(condition))     # noqa: E731
    age, score = Col("t0", 1), Col("t0", 2)
    over_60, over_240, score_over_60 = atom(Compare(age, ">", 60.0)), atom(Compare(score, ">", 240.0)), atom(Compare(score, ">", 60.0))
    shared = _stated(over_60) & _stated(over_240)
    assert shared and shared <= _lent(over_60) and shared <= _lent(over_240), "two numbers: two bounds under one comparison word"
    assert not (_stated(over_60) & _stated(score_over_60)) <= _lent(over_60), "one number fills one condition"
    columns = Atom(CompareColumns(age, ">", score), 1, condition_coordinates(CompareColumns(age, ">", score)))
    assert not _lent(columns) and _stated(columns) & _stated(over_60), "a comparison of two columns lends no word"
    reads = {"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count", "filter": [("Age", 0.5), ("Score", 0.45)]}
    ends = lambda listed, *tails: [count for line, count in listed.items() if any(line.endswith(tail) for tail in tails)]     # noqa: E731
    asked = []
    said, listed = _count_listed("how many people over 60 have a score above 240", PEOPLE, _counting_rule(reads, _compared({"60": OVER, "240": OVER}, asked)))
    assert sorted(asked) == ["240", "60"], asked
    # Ann Lee (65, 250) and Fay Abel (70, 241); Bo Ray's score and Al Hart's age and score are no higher
    assert ends(listed, "where Age is above 60 and Score is above 240", "where Score is above 240 and Age is above 60") == [2], listed
    # each number under its own comparison: "over 60 with a score below 240" (the reading's one comparison says above)
    said, listed = _count_listed("how many people over 60 have a score below 240", PEOPLE, _counting_rule(reads, _compared({"60": OVER, "240": UNDER})))
    assert ends(listed, "where Age is above 60 and Score is below 240", "where Score is below 240 and Age is above 60") == [1], listed     # Bo Ray
    assert not ends(listed, "where Age is below 60 and Score is above 240", "where Score is above 240 and Age is below 60"), "a number is built under its own comparison alone"
    # the call says neither number is a bound: the word is one condition's, as before
    said, listed = _count_listed("how many people over 60 have a score above 240", PEOPLE, _counting_rule(reads, _compared({})))
    assert ends(listed, "where Age is above 60 and Score is above 240", "where Score is above 240 and Age is above 60") == [], listed


def _held_against(lines, *numbers):
    """The read-as ``lines`` that hold a column against one of ``numbers``, whatever the comparison."""
    import re
    held = re.compile(rf" is (?:above|below|at least|at most|equal to|other than) (?:{'|'.join(numbers)})(?![\d.,])")
    return [line for line in lines if held.search(line)]


def _served_list(said):
    """The read-as lines of the list the answer is of, as the choice was asked about them: without the one another list
    chose instead, which an answer with a warning names last (_likeliest)."""
    lines = said.listed_read_as
    return lines[:-1] if said.instead and said.runner_up == len(lines) - 1 and lines[-1] == said.instead[0].read_as else lines


def _every_list(said):
    """The read-as lines of all the lists of an answer, each once."""
    return list(dict.fromkeys((*_served_list(said), *said.late_read_as, *said.kinds_read_as)))


def _number_in_words(number):
    """The reading call's answer that the question writes ``number`` as a word."""
    return {"stated_number": lambda asked: {next(option for option, text in asked["criteria"].items() if text == number): 0.9, NONE: 0.05}}


def _values_named(*values):
    """The value set call's answer that the question names ``values`` together, each as its option says it ("Stars = '3'")."""
    return {"value_set": lambda asked: {next(option for option, text in asked["criteria"].items() if text == " and ".join(values)): 0.9, NONE: 0.02}}


VETERANS = [["State", "Veterans", "Clinics"], ["Avon", 410.0, 36.0], ["Brill", 95.0, 41.0], ["Corley", 720.0, 12.0], ["Dunmoor", 55.0, 4.0], ["Esk", 530.0, 33.0],
            ["Farrow", 18.0, 1.0], ["Gale", 260.0, 52.0]]


def test_a_number_of_things_or_of_a_date_bounds_no_column() -> None:
    """Fresh dev FD-0141, 2026-12-25: "which three states had the largest veteran populations as of September 30" was
    answered of the states whose total is other than 3, and bounds of 30 took forty of its list's fifty places. A number
    bounds a column only where the question says so of it: the compared call reads what each one says there
    (closed.states_scores), no column is held against a day of a date, none against how many things are asked for but at
    most it (the first 3 by their place are those at 3 or less), and the rank keeps that many. Contrastive: of the same
    states, "with more than 30 clinics" is a bound of 30 beside the three asked for. Negative: a number the question
    does not write is another one's form and is not asked: "after 6 pm" is held as 18 and as 1080, "in their 50s" as 50
    and as 59."""
    from engine.program.closed import COMPARED, WORDED, states_scores, worded_scores
    three = 'State of the 3 lines with the highest Veterans on "States"'
    reads = {"form": "rank", "entity": "line", "direction": "highest", "measure": "Veterans", "shown": "State", "answer_type": "name"}
    said, listed, _transport = _all_listed("which three states had the largest veteran population as of September 30", VETERANS,
                                           _counting_rule(reads, {**_number_in_words("3"), **_compared({"30": A_TIME, "word": HOW_MANY})}), name="States")
    assert three in said.listed_read_as and [state for state, _figure in listed[three]] == ["Corley", "Esk", "Avon"], list(listed)[:5]
    bounds = [line for line in _held_against(_every_list(said), "3", "30") if " is at most 3" not in line]
    assert not bounds, bounds[:5]
    with_clinics = {**reads, "comparison": ">", "filter": "Clinics"}
    said, listed, _transport = _all_listed("which three states with more than 30 clinics had the largest veteran population", VETERANS,
                                           _counting_rule(with_clinics, {**_number_in_words("3"), **_compared({"30": OVER, "word": HOW_MANY})}), name="States")
    assert [state for state, _figure in listed.get(f"{three} where Clinics is above 30", ())] == ["Esk", "Avon", "Gale"], list(listed)[:5]
    # what is asked: the numbers as the question writes them
    counted = {"form": "agg", "aggregate": "count", "answer_type": "count"}
    for question, asked_of in (("how many people were seen after 6 pm", []), ("how many people are in their 50s", ["50"]), ("how many people scored 240 at 60", ["240", "60"])):
        asked = []
        _all_listed(question, PEOPLE, _counting_rule(counted, _compared({}, asked)), name="People")
        assert asked == asked_of, (question, asked)
    # each reading the call holds at a tenth or more, a percent at both sizes it is held at
    says = lambda scores, stated, held: sorted(name for name in states_scores(scores, {COMPARED + stated: held}) if name.startswith("states:"))     # noqa: E731
    assert says({}, "30", {"c07": 0.5, "c06": 0.12, "c05": 0.09, NONE: 0.2}) == ["states:30=count", "states:30=other", "states:30=time"]
    assert says({"number:0.35": 1.0}, "35", {"c00": 0.95}) == ["states:0.35=above", "states:35=above"]
    # what the number written as a word says is said of the one number so written, where the call says anything of it
    assert says({"worded:3": 2.0}, WORDED, {"c06": 0.9}) == ["states:3=count"]
    assert says({"worded:3": 2.0, "worded:1": 2.0}, WORDED, {"c06": 0.9}) == says({}, WORDED, {"c06": 0.9}) == says({"worded:3": 2.0}, WORDED, {"c06": 0.3, NONE: 0.6}) == []
    words = {"o03": "number:3", "o07": "number:7"}
    assert sorted(worded_scores({"number:3": 1.0}, words, {"o03": 0.6, "o07": 0.05, NONE: 0.02})) == ["number:3", "worded:3"], "a word held at under a tenth is none"
    assert worded_scores({}, words, {"o03": 0.3, NONE: 0.6}) == {} == worded_scores({}, words, None)


STATIONS = [["Code", "State", "Stations"], [47.0, "Avon", 900.0], [48.0, "Brill", 310.0], [49.0, "Corley", 45.0], [50.0, "Dunmoor", 520.0], [51.0, "Esk", 77.0],
            [52.0, "Farrow", 640.0], [53.0, "Gale", 12.0]]


def test_three_or_more_numbers_that_name_cells_are_named_together() -> None:
    """"Among state FIPS codes 48, 49, 50 and 51, which two had the most stations" offered each two of the four codes and
    no four, and no two of the best among them (2026-12-25). The numbers the compared call reads as what a cell holds,
    three or more of one column's, are one choice of values (decoder.one_of_atoms), and a rank of several keeps its
    lines among them. Contrastive: two codes are the pair they were. Negative: of numbers neither that call nor the set
    question reads as named together two at most are, and a rank keeps as many lines as are asked for, never as many as a
    code says where the question asks for how many."""
    import re
    codes = ("48", "49", "50", "51")
    reads = {"form": "rank", "entity": "line", "direction": "highest", "measure": "Stations", "shown": "State", "answer_type": "name", "filter": "Code",
             "value": [(f"Code = '{code}'", 0.24 - at / 100) for at, code in enumerate(codes)]}
    named = _values_named(*(f"Code = '{code}'" for code in codes))
    among = lambda lines: {tuple(re.findall(r'"(\d+)"', held.group())) for line in lines if (held := re.search(r'Code is "\d+"(?: or "\d+")+', line))}     # noqa: E731
    question = "among codes 48, 49, 50 and 51, which two have the most stations"
    said, listed, _transport = _all_listed(question, STATIONS, _counting_rule(reads, {**_number_in_words("2"), **named, **_compared({**dict.fromkeys(codes, IN_A_CELL), "word": HOW_MANY})}), name="Stations")
    assert among(_every_list(said)) == {codes}, among(_every_list(said))
    best = 'State of the 2 lines with the highest Stations on "Stations" where Code is "48" or "49" or "50" or "51"'
    assert [state for state, _figure in listed.get(best, ())] == ["Dunmoor", "Brill"], list(listed)[:5]
    said, listed, _transport = _all_listed(question, STATIONS, _counting_rule(reads, {**_number_in_words("2"), **_values_named("Code = '48'", "Code = '50'"), **_compared({"word": HOW_MANY})}), name="Stations")
    assert among(said.listed_read_as) and all(len(held) == 2 for held in among(said.listed_read_as)), among(said.listed_read_as)
    pair = {**reads, "value": [("Code = '48'", 0.45), ("Code = '50'", 0.45)]}
    said, listed, _transport = _all_listed("among codes 48 and 50, which has the most stations", STATIONS,
                                           _counting_rule(pair, {**_values_named("Code = '48'", "Code = '50'"), **_compared({"48": IN_A_CELL, "50": IN_A_CELL})}), name="Stations")
    assert among(_every_list(said)) == {("48", "50")}, among(_every_list(said))
    assert [state for state, _figure in listed.get('State of the line with the highest Stations on "Stations" where Code is "48" or "50"', ())] == ["Dunmoor"], list(listed)[:5]


# forty players, no two of one age or of one score: more numbers than a column is offered by its values
SCORERS = [["Player", "Age", "Score"]] + [[f"p{at}", 41.0 + at, 200.0 + 5 * (at * 7 % 40)] for at in range(40)]
WEEKS = [["Week", "Parcels", "Van"]] + [[1.0 + at, 100.0 + 13 * (at * 11 % 40), "north" if at % 3 else "south"] for at in range(40)]


def test_a_number_is_held_against_a_column_as_the_question_says_it_there() -> None:
    """"How many people over 60 have a score of 240": the question's one comparison word was the only one a condition could
    be built under, "over", and a score of 240 was none of the list's (made-up sheets, 2026-12-25). Of a number the
    compared call reads otherwise than any comparison the reading names, the column is held against it as it says
    (decoder.ops_of): equal to it where it is what a cell holds. And a time the question states ("week 12") is what a
    cell of a column of such times holds, where the reading asks a condition of that column. Contrastive: "over 60 with a
    score over 240" holds both under the one word. Negative: neither number is held under the other's comparison, and a
    week the reading asks no condition by keeps no lines."""
    reads = {"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count", "filter": [("Age", 0.5), ("Score", 0.45)]}
    said, listed, _transport = _all_listed("how many players over 60 have a score of 240", SCORERS, _counting_rule(reads, _compared({"60": OVER, "240": IN_A_CELL})), name="Players")
    assert listed.get('the number of lines on "Players" where Age is above 60 and Score is equal to 240') == ((1,),), list(listed)[:5]
    crossed = [line for line in _every_list(said) if " is above 240" in line or " is equal to 60" in line]
    assert not crossed, crossed[:5]
    said, listed, _transport = _all_listed("how many players over 60 have a score over 240", SCORERS, _counting_rule(reads, _compared({"60": OVER, "240": OVER})), name="Players")
    assert listed.get('the number of lines on "Players" where Age is above 60 and Score is above 240') == ((16,),) and not _held_against([line for line in listed if "equal to" in line], "60", "240"), list(listed)[:5]
    total = {"form": "agg", "aggregate": "sum", "measure": "Parcels", "answer_type": "number"}
    week = _compared({"12": A_TIME})
    said, listed, _transport = _all_listed("how many parcels went out in week 12", WEEKS, _counting_rule({**total, "filter": "Week"}, week), name="Weeks")
    assert listed.get('the total of Parcels on "Weeks" where Week is equal to 12') == ((113.0,),), list(listed)[:5]
    others = [line for line in _held_against(_every_list(said), "12") if " is equal to 12" not in line]
    assert not others, others[:5]
    said, listed, _transport = _all_listed("how many parcels went out in week 12", WEEKS, _counting_rule(total, week), name="Weeks")
    assert not _held_against(_every_list(said), "12"), _held_against(_every_list(said), "12")[:5]


BASKETS = [["Order", "Customer", "Units"], ["a1", "Ash", 14.0], ["a2", "Ash", 19.0], ["a3", "Bay", 15.0], ["a4", "Cove", 16.0], ["a5", "Cove", 17.0], ["a6", "Cove", 18.0],
           ["a7", "Dell", 11.0], ["a8", "Dell", 30.0], ["a9", "Elm", 10.0]]


def test_a_number_of_things_each_has_is_exactly_that_many() -> None:
    """"How many customers have 2 orders": a number of things that is no bound was tried as at least it, more than it and
    every other comparison (made-up sheets, 2026-12-25). A count of a group's lines is that number or is not
    (decoder.ops_of ``counted``): Ash and Dell. Contrastive: "more than 2 orders" and "at least 2 orders" are held so and
    are no exact count. Negative: no figure of a line is held equal to a number of things."""
    each = 'the number of different Customer on "Orders", each on {} 2 lines'
    reads = {"form": "agg", "aggregate": "countd", "answer_type": "count", "measure": "Customer", "key": "Customer"}
    kept = {"kept_groups": lambda asked: {"g02": 0.9, NONE: 0.05}}
    for question, says, way, held, count, others in (
            ("how many customers have 2 orders", HOW_MANY, {}, "exactly", 2, ("more than", "at least", "fewer than")),
            ("how many customers have more than 2 orders", OVER, {"comparison": ">"}, "more than", 1, ("exactly", "at least", "fewer than", "at most")),
            ("how many customers have at least 2 orders", OR_MORE, {"comparison": ">="}, "at least", 3, ("exactly", "fewer than", "at most"))):
        said, listed, _transport = _all_listed(question, BASKETS, _counting_rule({**reads, **way}, {**kept, **_compared({"2": says})}), name="Orders")
        assert said.kinds_asked and listed.get(each.format(held)) == ((count,),), (question, list(listed)[:5])
        assert not {each.format(other) for other in others} & {*_every_list(said)}, (question, [line for line in _every_list(said) if "each on" in line][:5])
        assert not [line for line in _every_list(said) if " is equal to 2" in line], question


DAILY = [["Day", "Takings", "Visits"]] + [[f"0{at}", 85.0 + 35 * at, 13.0 + at] for at in range(1, 10)]     # its days written with a nought before them
BUSES = [["Bus", "Leaves", "Arrives", "Seats"], ["b1", 5.0, 8.0, 40.0], ["b2", 6.0, 9.0, 52.0], ["b3", 7.0, 11.0, 48.0], ["b4", 8.0, 13.0, 30.0], ["b5", 9.0, 12.0, 61.0], ["b6", 10.0, 12.0, 20.0], ["b7", 9.0, 15.0, 33.0]]
LOANS = [["Loan", "Day", "Clock", "Quantity"], ["a", "2025-03-03", "16:10", 9.0], ["b", "2025-03-05", "17:40", 2.0], ["c", "2025-03-06", "18:15", 5.0], ["d", "2025-03-09", "19:05", 4.0], ["e", "2025-03-11", "09:30", 6.0], ["f", "2025-03-05", "20:20", 7.0]]


def _loan_times(name, question, state):
    """What a person reads of LOANS at its loading: Clock is a time of day."""
    return {NONE: 0.95} if name.endswith("_since") else {"of_day": 0.95} if "of_day" in question["criteria"] else {}


def _bounds_of(lines, *columns):
    """Every condition the read-as ``lines`` hold one of ``columns`` by a number under: "Week is above 38"."""
    import re
    held = re.compile(rf"\b(?:{'|'.join(columns)}) is (?:(?:above|below|at least|at most|equal to|other than) [\d.:]*\d|between \S+ and [\d.:]*\d)")
    return {found for line in lines for found in held.findall(line)}


def test_a_week_an_hour_or_a_day_bounds_the_column_that_numbers_them() -> None:
    """"What were total sales from week 3 to week 5" was the lines of weeks 3 and 5 (290 for 370), "after day 05" every
    line there is, and "between hour 9 and hour 11" two hours of three (the review of 2026-12-26): a number the compared
    call reads as a time bounded no column. It is a number of the column that numbers its weeks, days or hours, the one the
    reading asks a condition of: held under the comparison the reading names, or between the two ends of a stretch
    (decoder.numbers_times). Contrastive: where the reading asks a condition of a column of days or of times of day, the
    time is that column's, and no figure beside it is bounded by it ("after 5 pm with a quantity above 3"). Negative: a
    column the reading asks no condition of is held against no such number."""
    total, a_range = {"form": "agg", "aggregate": "sum", "answer_type": "number"}, {"number_range": _said_so("b00")}
    for question, rows, name, measure, column, named, stated, line, figure in (
            ("how many parcels went out from week 3 to week 5", WEEKS, "Weeks", "Parcels", "Week", {}, ("3", "5"), "Week is between 3 and 5", 1067.0),
            ("how many parcels went out after week 38", WEEKS, "Weeks", "Parcels", "Week", {"comparison": ">"}, ("38",), "Week is above 38", 811.0),
            ("total takings after day 05", DAILY, "Days", "Takings", "Day", {"comparison": ">"}, ("5",), "Day is above 5", 1390.0),
            ("total takings from day 03 to day 06", DAILY, "Days", "Takings", "Day", {}, ("3", "6"), "Day is between 3 and 6", 970.0),
            ("how many seats leave between hour 7 and hour 9", BUSES, "Buses", "Seats", "Leaves", {}, ("7", "9"), "Leaves is between 7 and 9", 172.0)):
        more = {**_compared(dict.fromkeys(stated, A_TIME)), **({} if named else a_range)}
        said, listed, _transport = _all_listed(question, rows, _counting_rule({**total, "measure": measure, "filter": column, **named}, more), name=name)
        assert listed.get(f'the total of {measure} on "{name}" where {line}') == ((figure,),), (question, list(listed)[:4])
        assert not _bounds_of(_every_list(said), *{*rows[0]} - {column}), (question, _bounds_of(_every_list(said), *{*rows[0]} - {column}))
        assert _bounds_of(_every_list(said), column) <= {line, *(f"{column} is equal to {number}" for number in stated)}, (question, _bounds_of(_every_list(said), column))
        said, listed, _transport = _all_listed(question, rows, _counting_rule({**total, "measure": measure, **named}, more), name=name)
        assert not _bounds_of(_every_list(said), *rows[0]), (question, "no condition is asked", _bounds_of(_every_list(said), *rows[0]))
    # contrastive: a day of a date and a time of day are the columns' that hold them
    over = {**total, "measure": "Quantity", "comparison": ">"}
    counted = {"form": "agg", "aggregate": "count", "answer_type": "count", "comparison": ">", "filter": [("Clock", 0.45), ("Quantity", 0.45)]}
    for question, wanted, says, held in (("total quantity after March 5", {**over, "filter": [("Day", 0.45), ("Quantity", 0.45)]}, {"5": A_TIME}, set()),
                                         ("how many loans were made after 17 with a quantity above 3", counted, {"17": A_TIME, "3": OVER}, {"Quantity is above 3"}),
                                         ("how many loans were made after hour 5 with a quantity above 3", counted, {"5": A_TIME, "3": OVER}, {"Quantity is above 3"})):
        said, listed, _transport = _asked_of_times(question, wanted, _compared(says), LOANS, _loan_times, "Loans")
        assert _bounds_of(_every_list(said), "Quantity") == held, (question, _bounds_of(_every_list(said), "Quantity"))
    said, listed, _transport = _asked_of_times("how many loans were made after 5 pm with a quantity above 3", counted, _compared({"3": OVER}), LOANS, _loan_times, "Loans")
    assert {"the number of lines on \"Loans\" where Clock is above 17:00": ((4,),), "the number of lines on \"Loans\" where Quantity is above 3": ((5,),)}.items() <= listed.items(), list(listed)[:5]
    assert "Quantity is above 5" not in _bounds_of(listed, "Quantity") and "Clock is above 5:00" not in _bounds_of(listed, "Clock"), _bounds_of(listed, "Quantity", "Clock")


def test_two_ranges_and_two_stretches_of_time_are_read_under_one_comparison() -> None:
    """"How many people aged between 18 and 35 earn between 400 and 700" kept the ages alone, and "leave between 6 and 9 and
    arrive between 9 and 12" was between 6 and 12 (made-up sheets, 2026-12-26): the question's one "between" was one
    condition's. The four ends of two ranges, or of two stretches of hours, join the reading as bounds:each, by which the
    conditions of both may read that word, and an end written twice ends both of them. Contrastive: the two ends of one
    range are one condition's, and name no other. Negative: a reading that holds no comparison is given none."""
    from engine.program.closed import COMPARED, compared_scores
    between = {"comparison:between": 1.0}

    def joined(question, says, scores=between):
        """The bounds: names that join the reading, ``says`` the compared call's likeliest option of each number."""
        read = compared_scores({**scores, **{f"number:{number}": 0.5 for number in says}}, {COMPARED + number: {option: 0.9, NONE: 0.05} for number, option in says.items()}, question)
        return {name for name in read if name.startswith("bounds:")}
    for question, says, scores, names in (
            ("how many people aged between 18 and 35 earn between 400 and 700", dict.fromkeys(("18", "35", "400", "700"), "c04"), between, {"bounds:each"}),
            ("how many people are aged between 18 and 35", dict.fromkeys(("18", "35"), "c04"), between, set()),
            ("which won between 3 and 5 games at home and between 5 and 8 away", dict.fromkeys(("3", "5", "8"), "c04"), between, {"bounds:each"}),
            ("which buses leave between 6 and 9 and arrive between 9 and 12", dict.fromkeys(("6", "9", "12"), "c07"), between, {"bounds:each"}),
            ("which buses leave between hour 9 and hour 11", dict.fromkeys(("9", "11"), "c07"), between, set()),
            ("how many people aged between 18 and 35 earn between 400 and 700", dict.fromkeys(("18", "35", "400", "700"), "c04"), {}, set())):
        assert joined(question, says, scores) == names, (question, joined(question, says, scores))
    counted, a_range = {"form": "agg", "aggregate": "count", "answer_type": "count"}, {"number_range": _said_so("b00")}
    for question, rows, name, columns, says, line, count, other in (
            ("how many people aged between 18 and 35 earn between 400 and 700", FAMILIES, "Families", ("Age", "Income"), {"18": AN_END, "35": AN_END, "400": AN_END, "700": AN_END}, "Age is between 18 and 35 and Income is between 400 and 700", 3, "35 and 400"),
            ("how many buses leave between 6 and 9 and arrive between 9 and 12", BUSES, "Buses", ("Leaves", "Arrives"), {"6": A_TIME, "9": A_TIME, "12": A_TIME}, "Arrives is between 9 and 12 and Leaves is between 6 and 9", 3, "6 and 12")):
        said, listed, _transport = _all_listed(question, rows, _counting_rule({**counted, "filter": [(column, 0.45) for column in columns]}, {**a_range, **_compared(says)}), name=name)
        assert listed.get(f'the number of lines on "{name}" where {line}') == ((count,),), (question, list(listed)[:5])
        assert not [held for held in _every_list(said) if f"between {other}" in held], (question, "a range runs from one of its own ends to the other")


CLIENTS = [["Order", "Customer", "Age", "Units"], ["a1", "Ash", 71.0, 14.0], ["a2", "Ash", 71.0, 19.0], ["a3", "Bay", 66.0, 15.0], ["a4", "Cove", 63.0, 16.0], ["a5", "Cove", 63.0, 17.0], ["a6", "Cove", 63.0, 18.0],
           ["a7", "Dell", 34.0, 11.0], ["a8", "Dell", 34.0, 30.0], ["a9", "Elm", 80.0, 10.0], ["b1", "Fox", 61.0, 12.0], ["b2", "Fox", 61.0, 13.0]]
EXAMS = [["Student", "Subject", "Score"], ["Amy", "Maths", 95.0], ["Amy", "Art", 91.0], ["Amy", "French", 60.0], ["Ben", "Maths", 97.0], ["Ben", "Art", 88.0], ["Ben", "French", 72.0],
         ["Cat", "Maths", 93.0], ["Cat", "Art", 96.0], ["Cat", "French", 92.0], ["Dov", "Maths", 55.0], ["Dov", "Art", 61.0], ["Dov", "French", 90.0]]


def test_a_count_beside_a_bound_is_that_many() -> None:
    """"How many customers over 60 have 2 orders" had nobody with 2 orders on its list: the question's one comparison word,
    "over", was the only one a count could be built under (made-up sheets, 2026-12-26). A number the compared call reads as
    how many things there are is what a count of lines is, whatever another number of the question is held under: Ash and
    Fox. Contrastive: "over 60 with more than 2 orders" holds both under the one word, Cove alone. Negative: no list holds
    the count of 2 under the other number's "over"."""
    reads = {"form": "agg", "aggregate": "countd", "answer_type": "count", "measure": "Customer", "key": "Customer", "comparison": ">", "filter": "Age"}
    kept = {"kept_groups": lambda asked: {"g02": 0.9, NONE: 0.05}}
    each = 'the number of different Customer on "Orders", each on {} 2 lines, among the lines where Age is above 60'
    for question, says, held, count, other in (("how many customers over 60 have 2 orders", HOW_MANY, "exactly", 2, "more than"), ("how many customers over 60 have more than 2 orders", OVER, "more than", 1, "exactly")):
        said, listed, _transport = _all_listed(question, CLIENTS, _counting_rule(reads, {**kept, **_compared({"60": OVER, "2": says})}), name="Orders")
        assert listed.get(each.format(held)) == ((count,),), (question, [line for line in listed if "each on" in line][:5])
        crossed = [line for line in _every_list(said) if f"each on {other} 2 " in line or "each on exactly 60 " in line]
        assert not crossed, (question, crossed[:5])


def test_a_number_in_words_beside_a_bound_keeps_its_own_comparison() -> None:
    """"Which students scored above 90 in at least two subjects" was answered who has more than two such lines (the review of
    2026-12-26): the reading call names one comparison for the whole question, and the number written as a word was held
    under it. What the compared call reads of that number is its own bound beside the other's (bounds:2=>=): Amy and Cat.
    Contrastive: "at least one subject" bounds nothing, as whoever is counted has one. Negative: two numbers written as
    words are told apart by no call, a word beside no other bound keeps the reading's one comparison, and the word's own is
    built for no list under another."""
    from engine.program.closed import COMPARED, WORDED, compared_scores
    held = {"comparison:>": 1.0, "number:90": 0.5, "number:2": 0.5, "number:1": 0.5, "number:10": 0.5}

    def joined(question, scores, says):
        read = compared_scores({**held, **scores}, {COMPARED + number: {option: 0.9, NONE: 0.05} for number, option in says.items()}, question)
        return {name for name in read if name.startswith("bounds:")}, read.get("comparison:>=", 0.0) > 0
    above, two = {"90": "c00"}, "who scored above 90 in at least two subjects"
    for question, scores, says, bounds, least in (
            (two, {"worded:2": 2.0}, {**above, WORDED: "c02"}, {"bounds:90=>", "bounds:2=>=", "bounds:each"}, True), ("who scored above 90 in at least one subject", {"worded:1": 2.0}, {**above, WORDED: "c02"}, {"bounds:90=>"}, False),
            ("who scored above 90 in more than one subject", {"worded:1": 2.0}, {**above, WORDED: "c00"}, {"bounds:90=>", "bounds:1=>", "bounds:each"}, False), (two, {"worded:2": 2.0}, {**above, WORDED: "c06"}, {"bounds:90=>"}, False),
            ("who of the ten scored above 90 in at least two subjects", {"worded:2": 2.0, "worded:10": 2.0}, {**above, WORDED: "c02"}, {"bounds:90=>"}, False), ("who passed at least two subjects", {"worded:2": 2.0}, {WORDED: "c02"}, set(), False)):
        assert joined(question, scores, says) == (bounds, least), (question, joined(question, scores, says))
    reads = {"form": "agg", "aggregate": "countd", "answer_type": "count", "measure": "Student", "key": "Student", "comparison": ">", "filter": "Score"}
    kept = {"kept_groups": lambda asked: {"g02": 0.9, NONE: 0.05}}
    each = 'the number of different Student on "Exams", each on {}, among the lines where Score is above 90'
    said, listed, _transport = _all_listed("how many students scored above 90 in at least two subjects", EXAMS, _counting_rule(reads, {**kept, **_number_in_words("2"), **_compared({"90": OVER, "word": OR_MORE})}), name="Exams")
    assert listed.get(each.format("at least 2 lines")) == ((2,),), [line for line in listed if "each on" in line][:5]
    crossed = [line for line in _every_list(said) if "each on more than 2 " in line or "Score is at least 90" in line]
    assert not crossed, crossed[:5]
    said, listed, _transport = _all_listed("how many students scored above 90 in at least one subject", EXAMS, _counting_rule(reads, {**kept, **_number_in_words("1"), **_compared({"90": OVER, "word": OR_MORE})}), name="Exams")
    assert not [line for line in _every_list(said) if "at least 1 line" in line or "Score is at least 90" in line], "at least one bounds nothing"
    assert listed.get('the number of different Student on "Exams" where Score is above 90') == ((3,),), list(listed)[:5]


SURVEY = [["Group", "Agree", "Asked"], ["Avon", 61.2, 120.0], ["Brill", 48.5, 240.0], ["Corley", 72.4, 90.0], ["Dunmoor", 33.1, 310.0], ["Esk", 50.0, 75.0], ["Farrow", 55.6, 140.0], ["Gale", 27.9, 66.0],
          ["Hart", 81.3, 52.0], ["Iver", 44.4, 130.0], ["Kemp", 66.7, 88.0]]


def test_a_share_in_words_is_not_how_many_things_there_are() -> None:
    """"In how many of the ten groups did at least half want to share" held its half for the count of the groups, and no
    column against it (the generated sweep, 2026-12-26): the compared call is asked once of the number a question writes
    as a word, and spoke of the ten. How many things there are is a whole number, and so is a year or a day, so a share is
    never said to be one, and stays the bound it is. Contrastive: a whole number so written is the count the call reads,
    and a half the call reads as a bound is that bound. Negative: where the reading holds both words, "ten" and "half", the
    call's one answer is given to neither."""
    from engine.program.closed import COMPARED, WORDED, states_scores
    says = lambda numbers, **held: {name for name in states_scores({f"worded:{number}": 2.0 for number in numbers}, {COMPARED + WORDED: held}) if name.startswith("states:")}     # noqa: E731
    for numbers, held, states in ((("0.5",), {"c06": 0.9}, set()), (("0.25",), {"c07": 0.9}, set()), (("10",), {"c06": 0.9}, {"states:10=count"}), (("10",), {"c07": 0.9}, {"states:10=time"}),
                                  (("0.5",), {"c02": 0.9}, {"states:0.5=least"}), (("10", "0.5"), {"c06": 0.9}, set()), (("10", "0.5"), {"c02": 0.9}, set())):
        assert says(numbers, **held) == states, (numbers, held, says(numbers, **held))
    reads = {"form": "agg", "aggregate": "count", "answer_type": "count", "comparison": ">=", "filter": "Agree"}
    half = {"stated_share": lambda asked: {"w00": 0.9, NONE: 0.05}}
    question = "in how many of the ten groups did at least half agree"
    for says_of_word in (HOW_MANY, OR_MORE):
        _said, listed, _transport = _all_listed(question, SURVEY, _counting_rule(reads, {**half, **_number_in_words("0.5"), **_compared({"word": says_of_word})}), name="Groups")
        assert listed.get('the number of lines on "Groups" where Agree is at least 50, over the number of lines on "Groups"') == ((0.6,),), (says_of_word, list(listed)[:5])
        assert 'the number of lines on "Groups" where Agree is at least 50' in listed, (says_of_word, list(listed)[:5])
    # a whole number the call reads as how many things there are bounds no column
    said, _listed, _transport = _all_listed("how many of the ten groups agree", SURVEY, _counting_rule(reads, {**_number_in_words("10"), **_compared({"word": HOW_MANY})}), name="Groups")
    assert not _bounds_of(_every_list(said), "Agree", "Asked"), _bounds_of(_every_list(said), "Agree", "Asked")


WITHIN_REACH = [["Province", "Within 5 km", "5 to 10 km", "Over 10 km"], ["Ash", 61.2, 20.1, 18.7], ["Birch", 48.9, 24.6, 26.5], ["Cedar", 55.3, 18.2, 26.5], ["Dell", 72.8, 14.0, 13.2], ["Elm", 50.4, 21.7, 27.9]]


def test_half_the_people_is_fifty_in_a_column_of_percents() -> None:
    """"Do at least half the people live within 5 km of a store in every province" was served Yes over percents of 61.2, 48.9
    and 55.3 (a table of the sweep, 2026-12-26), where 48.9 says No: the half was held as 0.5, which every percent is
    above. The half stands at the scale of the column it is held against, 50 of a column out of a hundred, on each list,
    whether the question is read as asking it of every line or of the lowest figure. Contrastive: of the same figures
    written out of one it is 0.5, and no list holds 50. Negative: a question that states its share twice, "at least 50%
    of the people ... in at least half of the provinces", holds each: the column against 50, and the provinces that are
    so against half of them all."""
    import re
    of_one = [WITHIN_REACH[0], *([name, *(round(figure / 100, 4) for figure in figures)] for name, *figures in WITHIN_REACH[1:])]
    every = {"form": "check", "quantifier": "every", "aggregate": "count", "filter": "Within 5 km", "comparison": ">=", "answer_type": "yes"}
    lowest = {"form": "check", "quantifier": "versus", "aggregate": "min", "measure": "Within 5 km", "comparison": ">=", "answer_type": "yes"}

    def asked(question, rows, reads, needle, **more):
        half = {"stated_share": lambda _asked: {"w00": 0.9, NONE: 0.05}, **_number_in_words("0.5"), **_compared({"word": OR_MORE, **more})}
        said, _listed, transport = _all_listed(question, rows, _picking(_counting_rule(reads, half), needle), name="Reach")
        assert said.kind == ANSWERED and needle in said.read_as, (question, said.kind, said.read_as)
        lines = [line for offered in _lists_offered(said, transport).values() for line, _given in offered if ", over " not in line and " % of " not in line]
        return said.rows, {held for line in lines for held in re.findall(r"km(?: on \"Reach\")? is at least ([\d.]+)", line)}
    question = "do at least half the people live within 5 km of a store in every province"
    for reads, line in ((every, "whether every line on \"Reach\" also has Within 5 km is at least "), (lowest, "whether the lowest of Within 5 km on \"Reach\" is at least ")):
        assert asked(question, WITHIN_REACH, reads, f"{line}50") == ((("False",),), {"50"}), "Birch's 48.9 is under half"
        assert asked(question, of_one, reads, f"{line}0.5") == ((("False",),), {"0.5"}), "and so is its 0.489 of a column out of one"
    rows, held = asked("do at least 50% of the people live within 5 km of a store in at least half of the provinces", WITHIN_REACH, {**every, "quantifier": "versus"},
                       "whether the number of lines on \"Reach\" where Within 5 km is at least 50, over the number of lines on \"Reach\" is at least 0.5", **{"50": OR_MORE})
    assert rows == (("True",),) and held == {"50"}, ("four of the five provinces", rows, held)


HOTELS = [["Hotel", "Stars", "Price"], ["Avon", 3.0, 80.0], ["Brill", 4.0, 60.0], ["Corley", 3.0, 95.0], ["Dunmoor", 5.0, 40.0], ["Esk", 3.0, 70.0], ["Farrow", 3.0, 120.0], ["Gale", 5.0, 300.0],
          ["Hart", 5.0, 210.0], ["Iver", 5.0, 150.0], ["Kemp", 5.0, 175.0], ["Lund", 5.0, 160.0], ["Moss", 5.0, 90.0], ["Nash", 2.0, 30.0]]


def test_a_number_the_question_states_twice_is_read_twice() -> None:
    """How many lines a rank keeps is no bound of a column too ("which three states had the most stations" kept those whose
    total is other than 3), so once that was refused "which three 3-star hotels are the cheapest" lost its three of three
    stars (2026-12-25). A number the question writes twice, in digits or once in digits and once as a word
    (worded:<number>, decoder.stated_twice), may be both. Contrastive: "which 3 hotels are the cheapest" over the same
    sheet states it once, in digits or as a word, and no list keeps the three of three stars. Negative: a star of its own
    ("which three 5-star hotels") needs no second writing."""
    three = 'Hotel of the 3 lines with the lowest Price on "Hotels"'
    reads = {"form": "rank", "entity": "line", "direction": "lowest", "measure": "Price", "shown": "Hotel", "answer_type": "name", "filter": "Stars"}
    of_stars = lambda stars: ({**reads, "value": f"Stars = '{stars}'"}, _values_named(f"Stars = '{stars}'"))     # noqa: E731
    wanted, named = of_stars("3")
    for question, more, held in (("which three 3-star hotels are the cheapest", {**_number_in_words("3"), **_compared({"3": IN_A_CELL, "word": HOW_MANY})}, ["Esk", "Avon", "Corley"]),
                                 ("which 3 3-star hotels are the cheapest", _compared({"3": HOW_MANY}), ["Esk", "Avon", "Corley"]),
                                 ("which 3 hotels are the cheapest", _compared({"3": HOW_MANY}), []), ("which three hotels are the cheapest", {**_number_in_words("3"), **_compared({"word": HOW_MANY})}, [])):
        said, listed, _transport = _all_listed(question, HOTELS, _counting_rule(wanted, {**named, **more}), name="Hotels")
        assert [hotel for hotel, _price in listed.get(f'{three} where Stars is "3"', ())] == held, (question, list(listed)[:5])
        assert [hotel for hotel, _price in listed.get(three, ())] == ["Nash", "Dunmoor", "Brill"], (question, list(listed)[:5])
    wanted, named = of_stars("5")
    said, listed, _transport = _all_listed("which three 5-star hotels are the cheapest", HOTELS, _counting_rule(wanted, {**named, **_number_in_words("3"), **_compared({"5": IN_A_CELL, "word": HOW_MANY})}), name="Hotels")
    assert [hotel for hotel, _price in listed.get(f'{three} where Stars is "5"', ())] == ["Dunmoor", "Moss", "Iver"], list(listed)[:5]
    said, listed, _transport = _all_listed("the top 5 5-star hotels by price", HOTELS, _counting_rule({**wanted, "direction": "highest"}, {**named, **_compared({"5": IN_A_CELL})}), name="Hotels")
    assert [hotel for hotel, _price in listed.get('Hotel of the 5 lines with the highest Price on "Hotels" where Stars is "5"', ())] == ["Gale", "Hart", "Kemp", "Lund", "Iver"], list(listed)[:5]


CROWD = [["Name", "Age", "Town"], ["ann", 4.0, "Hull"], ["bob", 12.0, "York"], ["cal", 18.0, "Hull"], ["dee", 22.0, "York"], ["eve", 25.0, "Hull"], ["fay", 30.0, "York"], ["gus", 31.0, "Hull"],
         ["hal", 47.0, "York"], ["ida", 50.0, "Hull"], ["jon", 64.0, "York"]]


def test_the_numbers_of_three_ranges_are_spent_on_them() -> None:
    """"Which age group has the most people: under 18, 18-30, 30-50 or over 50" filled its list with "Age is between 18 and
    30" and "the 18 values of Age", and the four ranges stood nowhere on it (made-up sheets, 2026-12-25). A number the
    question writes only in the three ranges or more it states as groups is no bound, no value and no count on any list,
    whatever the compared call reads of it. Contrastive: "the 2 age groups" are how many the ranking keeps, and a number
    written once more beside the ranges bounds a column. Negative: two ranges may be two figures set against each other,
    and their numbers bound the column still."""
    import re
    rank = {"form": "rank", "aggregate": "count", "answer_type": "name", "entity": "Age", "key": "Age", "direction": "highest", "filter": "Age"}
    a_range, ends = {"number_range": _said_so("b00")}, _compared({"18": AN_END, "30": AN_END, "50": AN_END})
    named = {"value": lambda asked: {**{_option(asked, f"'{number}'"): 0.25 for number in (18, 30, 50)}, NONE: 0.2}}     # each a cell of the column too
    ranges = "under 18, 18-30, 30-50 or over 50"

    def listed(question, wanted, more):
        """Every list's lines, without the ranges each names, and the answer."""
        said, _listed, _transport = _all_listed(question, CROWD, _counting_rule(wanted, more), name="Crowd")
        return [re.sub(r"\(<18[^()]*\)", "", line) for line in _every_list(said)], said
    writes = lambda lines, *numbers: [line for line in lines if re.search(rf"\b(?:{'|'.join(numbers)})\b", line)]     # noqa: E731
    top = f'the range of Age ({", ".join(("<18", "18-30", "30-50", ">50"))}) with the most lines on "Crowd"'
    for wanted, more in ((rank, {**a_range, **ends}), ({**rank, "comparison": ">"}, _compared({"18": UNDER, "30": OVER, "50": OVER})),
                         (rank, {**_compared({"18": IN_A_CELL, "30": IN_A_CELL, "50": HOW_MANY}), **named}), (rank, _compared({}))):
        lines, said = listed(f"which age group has the most people: {ranges}", wanted, more)
        assert (said.read_as, said.rows) == (top, (("18-30", 4),)), (said.read_as, said.rows)
        assert len(lines) >= 50 and not writes(lines, "18", "30", "50"), writes(lines, "18", "30", "50")[:5]
    lines, said = listed(f"the 2 age groups with the most people: {ranges}", rank, {**a_range, **ends, **_compared({"2": HOW_MANY, "18": AN_END, "30": AN_END, "50": AN_END})})
    assert said.read_as == top.replace("the range of", "the 2 ranges of") and said.rows == (("18-30", 4), ("30-50", 3)), (said.read_as, said.rows)
    lines, said = listed(f"of the people over 18, which town has the most, and by age group: {ranges}", {**rank, "comparison": ">", "key": "Town", "entity": "Town"}, _compared({"18": OVER, "30": AN_END, "50": AN_END}))
    assert 'the Town with the most lines on "Crowd" where Age is above 18' in lines and not writes(lines, "30", "50"), writes(lines, "30", "50")[:5]
    lines, said = listed("how many people are between 18 and 30 or between 30 and 50", {**rank, "form": "agg", "answer_type": "count"}, {**a_range, **ends, **named})
    assert {f'the number of lines on "Crowd" where Age is between {low} and {high}' for low, high in ((18, 30), (30, 50))} <= set(lines), lines[:8]


CLUB = [["Member", "Town", "Age", "Fee"], ["ann", "Hull", 22.0, 30.0], ["bob", "York", 35.0, 45.0], ["cal", "Hull", 60.0, 50.0], ["dee", "York", 71.0, 20.0], ["eve", "Hull", 59.0, 25.0], ["fay", "York", 28.0, 60.0],
        ["gus", "Hull", 50.0, 15.0], ["hal", "York", 66.0, 35.0], ["ida", "Hull", 30.0, 40.0]]
HOMES = [["Home", "Bedrooms", "Price"], ["h1", 1.0, 120.0], ["h2", 2.0, 150.0], ["h3", 3.0, 210.0], ["h4", 5.0, 400.0], ["h5", 2.0, 170.0], ["h6", 4.0, 320.0], ["h7", 1.0, 100.0], ["h8", 3.0, 230.0], ["h9", 7.0, 520.0]]
TEAMS = [["Team", "Won", "Lost", "Drawn"], ["Ash", 3.0, 5.0, 2.0], ["Bay", 4.0, 6.0, 0.0], ["Cole", 5.0, 2.0, 3.0], ["Dale", 5.0, 4.0, 1.0], ["Elm", 6.0, 1.0, 3.0], ["Fen", 2.0, 5.0, 3.0], ["Gill", 4.0, 5.0, 1.0]]


def _compared_shares(way):
    """The compared call's answers: of each stated number the share ``way`` gives each option, else none."""
    return {f"compared_{at}": lambda question: way.get(question["instructions"].split("the number ", 1)[1].split(".", 1)[0], {NONE: 0.9}) for at in range(8)}


def _bands_joined(question, says, scores):
    """(the bands: names, all the scores) of the late reading, ``says`` the compared call's shares of each number, the
    sorted call's under "several"."""
    from engine.program.closed import COMPARED, compared_scores
    read = compared_scores(scores, {name if name == "several" else COMPARED + name: {NONE: 0.02, **held} for name, held in says.items()}, question)
    return {name.split(":", 1)[1] for name in read if name.startswith("bands:")}, read


def test_the_groups_a_question_tells_apart_by_a_number_are_a_figure_each() -> None:
    """"What are the total monthly fees of members under 60 and of members aged 60 and over" was one total, and "the average
    price of homes with 1, 2, 3 and 4 or more bedrooms" that of the homes of four (made-up sheets, 2026-12-26): the
    question's writing alone states no ranges there. What the compared call reads of each number does: a low side and a
    high one, of one number the question writes twice or of two, and numbers one by one with all above the last
    (closed.groups_said). Contrastive: "over 30 and under 50" is one range, whose ends no two groups lie on either side of;
    numbers with a gap between them, two of them or none that is open, state no groups; and a number written once is one
    bound, however the call parts it. Negative: only of a question of a figure for each group, or of several figures: of the
    same words asked one figure no list holds a group."""
    from engine.program.closed import groups_said
    each_sum = {"form": "breakdown", "aggregate": "sum", "measure": "Fee", "key": "Age", "filter": "Age", "comparison": "<", "answer_type": "number"}
    each_price = {**each_sum, "aggregate": "avg", "measure": "Price", "key": "Bedrooms", "filter": "Bedrooms", "comparison": ">="}
    several = {"several": lambda asked: {"q00": 0.95, NONE: 0.03}}
    sixty = "what are the total fees of members under 60 and of members aged 60 and over"
    either, rooms = {"60": {"c01": 0.51, "c02": 0.41}}, {**dict.fromkeys(("1", "2", "3"), {"c05": 0.9}), "4": {"c02": 0.9}}
    homes = "what is the average price of homes with 1, 2, 3 and 4 or more bedrooms"
    for question, rows, name, wanted, says, line, figures in (
            (sixty, CLUB, "Club", each_sum, either, "the total of Fee for each range of Age (<60, 60+)", (("<60", 215.0), ("60+", 105.0))),
            ("total fee of those under 30 and of those over 50", CLUB, "Club", each_sum, {"30": {"c01": 0.9}, "50": {"c00": 0.9}}, "the total of Fee for each range of Age (<30, >50)", (("<30", 90.0), (">50", 130.0))),
            ("total fee of those under 30, 30 to 50 and over 50", CLUB, "Club", each_sum, {"30": {"c01": 0.5, "c04": 0.4}, "50": {"c00": 0.5, "c04": 0.4}}, "the total of Fee for each range of Age (<30, 30-50, >50)", (("<30", 90.0), ("30-50", 100.0), (">50", 130.0))),
            (homes, HOMES, "Homes", each_price, rooms, "the average of Price for each range of Bedrooms (1, 2, 3, 4+)", (("1", 110.0), ("2", 160.0), ("3", 220.0), ("4+", 1240 / 3)))):
        for way, asked in ((wanted, {}), ({**wanted, "form": "agg"}, several)):     # a figure for each group, or several figures of all the lines
            said, listed, _transport = _all_listed(question, rows, _counting_rule(way, {**asked, **_compared_shares(says)}), name=name)
            held = listed.get(f'{line} on "{name}"') or dict(zip(said.kinds_read_as, said.kinds_rows)).get(f'{line} on "{name}"') or ()
            assert [label for label, _figure in held] == [label for label, _figure in figures] and all(abs(one[1] - other[1]) < 1e-9 for one, other in zip(held, figures)), (question, way["form"], held)
        if " to " not in question:     # those three ranges are read from the question's own writing, whatever is asked
            said, _listed, _transport = _all_listed(question, rows, _counting_rule({**wanted, "form": "agg"}, _compared_shares(says)), name=name)
            assert not [held for held in _every_list(said) if "each range of" in held], (question, "one figure is asked")
    low, high, value = {"c01": 0.9}, {"c00": 0.9}, {"c05": 0.9}
    told = lambda question, says: groups_said({f"compared:{number}": held for number, held in says.items()}, question)     # noqa: E731
    for question, says, groups in ((sixty, either, ("<60", "60+")), ("who is under 60 or 60", either, ("<60", "60+")), ("who is under 60", either, ()), ("who is 30 or younger and who 50 or older", {"30": {"c03": 0.9}, "50": {"c02": 0.9}}, ("<=30", "50+")),
                                   ("who is over 30 and under 50", {"30": high, "50": low}, ()), ("who is under 30, under 40 and over 50", {"30": low, "40": low, "50": high}, ()), (homes, rooms, ("1", "2", "3", "4+")),
                                   ("homes with 1, 2 and 4 or more bedrooms", {"1": value, "2": value, "4": {"c02": 0.9}}, ()), ("homes with 1, 2 and 3 bedrooms", dict.fromkeys("123", value), ()), ("homes with 1 and 2 or more bedrooms", {"1": value, "2": {"c02": 0.9}}, ())):
        assert told(question, says) == groups, (question, told(question, says))
    # joined where a figure for each group is asked, and where several are, whose reading then holds the groups' form as well as it holds any other's, by the columns they are a condition of
    reads = {"comparison:<": 1.0, "number:60": 0.5, "form:agg": 3.0, "form:breakdown": -2.0, "filter:t0.2": 2.5, "key:t0.2": -4.0, "key:t0.1": 1.0}
    assert _bands_joined(sixty, either, reads)[0] == set() == _bands_joined(sixty, {**either, "several": {"q00": 0.4}}, reads)[0]
    assert _bands_joined(sixty, either, {**reads, "form:breakdown": 0.5})[0] == {"<60|60+"}
    bands, read = _bands_joined(sixty, {**either, "several": {"q00": 0.9}}, reads)
    assert bands == {"<60|60+"} and (read["form:breakdown"], read["key:t0.2"], read["key:t0.1"]) == (3.0, 2.5, 1.0), (bands, read)


def test_a_range_open_the_other_way_is_no_group() -> None:
    """"How many teams won 3 to 5 games, lost at most 5 and drew fewer than 3" was read as three groups, under 3, 3 to 5 and
    over 5, and no condition took its numbers (made-up sheets, 2026-12-26): the ranges are read from the question's writing
    alone, whichever side of a number its words mean. An open side whose number the compared call reads as a bound the other
    way is dropped, and a single range left is no groups. Contrastive: "under 18, 18-30, 30-50 or over 50" keeps all four, and
    so does a question that writes an end's number once more for a bound of its own ("of the people over 18, ..."): each
    writing has its place. Negative: a number the call reads neither way, or as its own side means it too, drops nothing; and
    the foot of the ranges written alone is the number itself where the call says so ("1, 2-3 or 4+ bedrooms")."""
    counted = {"form": "agg", "aggregate": "count", "answer_type": "count", "comparison": "<", "filter": [("Won", 0.32), ("Lost", 0.31), ("Drawn", 0.3)]}
    question = "how many teams won 3 to 5 games, lost at most 5 and drew fewer than 3"
    says = {"3": {"c04": 0.5, "c01": 0.45}, "5": {"c04": 0.5, "c03": 0.45}}
    said, listed, _transport = _all_listed(question, TEAMS, _counting_rule(counted, {"number_range": _said_so("b00"), **_compared_shares(says)}), name="Teams")
    assert listed.get('the number of lines on "Teams" where Won is between 3 and 5 and Lost is at most 5 and Drawn is below 3') == ((3,),), list(listed)[:6]
    assert not [line for line in said.late_read_as if "range of" in line], [line for line in said.late_read_as if "range of" in line][:3]
    kept = lambda question, says, bands: _bands_joined(question, says, {f"bands:{bands}": 1.0, "comparison:<": 1.0, "comparison:>": 1.0})[0]     # noqa: E731
    ages, four = "which age group has the most people: under 18, 18-30, 30-50 or over 50", "<18|18-30|30-50|>50"
    below, above = {"c01": 0.6, "c04": 0.3}, {"c00": 0.6, "c04": 0.3}
    for question, says, bands, held in (
            (question, says, "<3|3-5|>5", set()), (ages, {"18": below, "50": above}, four, {four}), ("of the people over 18, " + ages, {"18": {"c00": 0.6, "c04": 0.3}, "50": above}, four, {four}),
            ("people 18-30, 30-50 and no more than 50 of them", {"50": {"c03": 0.6, "c04": 0.3}}, "18-30|30-50|50+", {"18-30|30-50"}), ("people 18-30, 30-50 and more than 18 of them", {"18": {"c00": 0.6, "c04": 0.3}}, "<18|18-30|30-50", {"18-30|30-50"}),
            (ages, {"18": {"c04": 0.9}, "50": {"c04": 0.9}}, four, {four}), (ages, {"18": {"c01": 0.5, "c00": 0.4}, "50": {"c00": 0.5, "c03": 0.4}}, four, {four}), (ages, {}, four, {four}),
            ("how many are up to 17, 18-34, 35-64", {"17": {"c03": 0.9}}, "<=17|18-34|35-64", {"<=17|18-34|35-64"}), ("homes of 1, 2-3 or 4+ bedrooms", {"1": {"c05": 0.8, "c03": 0.1}}, "<=1|2-3|4+", {"1|2-3|4+"}),
            ("homes of 1, 2-3 or 4+ bedrooms", {}, "<=1|2-3|4+", {"<=1|2-3|4+"})):
        assert kept(question, says, bands) == held, (question, says, kept(question, says, bands))


FAMILIES = [["Name", "Age", "Children", "Income"], ["ann", 17.0, 3.0, 410.0], ["bob", 21.0, 1.0, 520.0], ["cal", 24.0, 3.0, 390.0], ["dee", 29.0, 4.0, 610.0], ["eve", 33.0, 0.0, 705.0],
            ["fay", 34.0, 3.0, 455.0], ["gus", 41.0, 5.0, 640.0], ["hal", 52.0, 2.0, 980.0], ["ida", 60.0, 1.0, 150.0]]


def test_a_range_stands_beside_the_other_numbers_of_its_question() -> None:
    """"How many people aged between 18 and 35 have more than 2 children" was counted over ages of 2 to 18 (made-up sheets,
    2026-12-25): a range ran between any two numbers of its question. It runs between the two the compared call reads as
    a range's ends, on every list, whatever other number stands beside them: a bound is held against its own column, and
    of two ranges neither runs from an end of the one to an end of the other. Contrastive: "between 400k and 700k" is
    400,000 to 700,000 in a sheet that writes its figures in full, 400 to 700 in one of thousands, and never 400 to
    400,000. Negative: how many of the oldest are asked for ends no range, and none is built where no range is asked."""
    import re
    counted = {"form": "agg", "aggregate": "count", "answer_type": "count"}
    a_range, the_lines = {"number_range": _said_so("b00")}, 'the number of lines on "Families"'
    aged, asks_both = {"18": AN_END, "35": AN_END}, {"filter": [("Age", 0.45), ("Children", 0.45)]}

    def ranges(question, wanted, more, rows=FAMILIES):
        """The answer, and the ends of every range any list holds."""
        said, _listed, _transport = _all_listed(question, rows, _counting_rule({**counted, **wanted}, more), name="Families")
        return said, {ends for line in _every_list(said) for ends in re.findall(r"between (\S+) and (\S+)", line)}
    question = "how many people aged between 18 and 35 have more than 2 children"
    said, held = ranges(question, {**asks_both, "comparison": ">"}, {**a_range, **_compared({**aged, "2": OVER})})
    assert (said.read_as, said.rows) == (f"{the_lines} where Age is between 18 and 35 and Children is above 2", ((3,),)) and held == {("18", "35")}, (said.read_as, said.rows, held)
    said, held = ranges("how many people aged between 18 and 35 earn between 400 and 700", {"filter": [("Age", 0.45), ("Income", 0.45)]}, {**a_range, **_compared({**aged, "400": AN_END, "700": AN_END})})
    assert held == {("18", "35"), ("400", "700")}, held
    # contrastive: an amount at the size the question writes it in, and at the one the sheet does
    thousands = {name: _said_so("g03") for name in ("written_magnitude", "number_magnitude", "magnitude_0", "magnitude_1")}
    in_full = [FAMILIES[0], *([*row[:3], row[3] * 1000] for row in FAMILIES[1:])]
    for rows, ends in ((in_full, ("400000", "700000")), (FAMILIES, ("400", "700"))):
        said, held = ranges("how many people earn between 400k and 700k", {"filter": "Income"}, {**a_range, **thousands, **_compared({"400": AN_END, "700": AN_END})}, rows)
        assert (said.read_as, said.rows) == (f"{the_lines} where Income is between {ends[0]} and {ends[1]}", ((5,),)), (said.read_as, said.rows)
        assert held == {("400000", "700000"), ("400", "700")}, held
    # negative: how many things are asked for, and no range asked
    said, held = ranges("how many of the 3 oldest people aged between 18 and 35 have children", {"filter": "Age"}, {**a_range, **_compared({**aged, "3": HOW_MANY})})
    assert held == {("18", "35")}, held
    said, held = ranges(question, {**asks_both, "comparison": ">"}, _compared({"18": OVER, "35": OVER, "2": OVER}))
    assert held == set(), held


GAMES = [["Game", "Season", "Opponent", "Score", "Crowd"], [1.0, "2010-11", "Rovers", "3-1", 900.0], [2.0, "2010-11", "City", "2-4", 410.0], [3.0, "2011-12", "United", "0-0", 1250.0],
         [4.0, "2011-12", "Rovers", "2-4", 700.0], [5.0, "2011-12", "City", "1-1", 380.0], [6.0, "2012-13", "United", "4-2", 1600.0]]


def test_a_range_with_a_plain_hyphen_keeps_the_lines_between_its_ends() -> None:
    """"How many people are aged 18-35" counted every line, and of "grades 6,7,8" no number was read (made-up sheets,
    2026-12-26): a plain hyphen hid the second end of a range, and the commas of a list its numbers. The late list holds
    the lines between the two ends, of two such ranges those between both, and of a list the lines that hold one of its
    numbers. Contrastive: a score and a season a cell holds are that cell's own ("how many games ended 2-4"), whichever of
    their numbers the compared call is asked of, and no list holds a range. Negative: the stock list, and the choice it is
    asked with, holds the second end nowhere."""
    import re
    counted, a_range = {"form": "agg", "aggregate": "count", "answer_type": "count"}, {"number_range": _said_so("b00")}
    aged, earning = {"18": AN_END, "35": AN_END}, {"400": AN_END, "700": AN_END}

    def ask(question, wanted, more, rows, name):
        said, listed, transport = _all_listed(question, rows, _counting_rule({**counted, **wanted}, more), name=name)
        return listed, {ends for line in _every_list(said) for ends in re.findall(r"between (\S+) and (\S+)", line)}, [lines for _body, lines in _choice_bodies(transport)]
    for question, column, says, line, count, ends in (
            ("how many people are aged 18-35", "Age", aged, "Age is between 18 and 35", 5, {("18", "35")}), ("how many people earn $400-700 a week", "Income", earning, "Income is between 400 and 700", 5, {("400", "700")}),
            ("how many people aged 18-35 earn 400-700 a week", [("Age", 0.45), ("Income", 0.45)], {**aged, **earning}, "Age is between 18 and 35 and Income is between 400 and 700", 3, {("18", "35"), ("400", "700")})):
        listed, held, lists = ask(question, {"filter": column}, {**a_range, **_compared(says)}, FAMILIES, "Families")
        assert listed.get(f'the number of lines on "Families" where {line}') == ((count,),) and held == ends, (question, list(listed)[:4], held)
        seconds = [sum(re.search(r"\b(?:35|700)\b", offered) is not None for offered in lines) for lines in lists]
        assert len(lists) == 2 and min(seconds) == 0 < max(seconds), (question, "the stock list holds the second end nowhere", seconds)
    children = [f"Children = '{number}'" for number in (1, 2, 3)]
    listed, held, _lists = ask("how many people have 1,2 or 3 children", {"filter": "Children", "value": [(value, 0.3) for value in children]}, {**_values_named(*children), **_compared(dict.fromkeys("123", IN_A_CELL))}, FAMILIES, "Families")
    assert listed.get('the number of lines on "Families" where Children is "1" or "2" or "3"') == ((6,),) and held == set(), (list(listed)[:4], held)
    for question, value, says, line, count in (("how many games ended 2-4", "Score = '2-4'", {"2": IN_A_CELL, "4": IN_A_CELL}, 'Score is "2-4"', 2), ("how many games ended 4-2", "Score = '4-2'", {"4": IN_A_CELL}, 'Score is "4-2"', 1),
                                               ("how many games were played in the 2011-12 season", "Season = '2011-12'", {}, 'Season is "2011-12"', 3)):
        listed, held, _lists = ask(question, {"value": value}, {**_values_named(value), **_compared(says)}, GAMES, "Games")
        assert listed.get(f'the number of lines on "Games" where {line}') == ((count,),) and held == set(), (question, list(listed)[:4], held)


def test_a_cell_that_ends_a_range_says_nothing_against_the_range() -> None:
    """"How many people are aged 25-34", of a sheet with somebody of 25 and somebody of 34, had its range behind every other
    reading (made-up sheets, 2026-12-26): a range reads its two ends as cells of the column too, and the reading call had
    said that the question names no such cell. An end's cell counts nothing against the range. Contrastive: ends that no
    cell holds were never cells the reading could deny, and that range stands first as well. Negative: a cell the reading
    names keeps its score, one it denies stays denied where no range is read, and a bound is no cell's value: "over 25"
    is not the lines of 25."""
    from engine.program.closed import COMPARED, compared_scores
    counted, a_range = {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Age"}, {"number_range": _said_so("b00")}
    for low, high, count in ((17, 33, 5), (21, 34, 5), (18, 35, 5)):
        said, listed, _transport = _all_listed(f"how many people are aged {low}-{high}", FAMILIES, _counting_rule(counted, {**a_range, **_compared({str(low): AN_END, str(high): AN_END})}), name="Families")
        assert said.late_asked and next(iter(listed.items())) == (f'the number of lines on "Families" where Age is between {low} and {high}', ((count,),)), (low, high, list(listed)[:4])
    cells = {"number:25": 0.5, "value:t0.1=25": -3.0, "value:t0.2=25": 2.0, "value:t0.1=250": -3.0}
    read = lambda question, comparison, says: {name: score for name, score in compared_scores({**cells, comparison: 1.0}, {COMPARED + "25": {says: 0.9, NONE: 0.05}}, question).items() if name.startswith("value:")}     # noqa: E731
    denied = {name: score for name, score in cells.items() if name.startswith("value:")}
    assert read("aged 25-34", "comparison:between", "c04") == read("from week 25 to week 34", "comparison:between", "c07") == {**denied, "value:t0.1=25": 0.0}, read("aged 25-34", "comparison:between", "c04")
    assert read("aged 25-34", "comparison:>", "c04") == denied, read("aged 25-34", "comparison:>", "c04")
    over = read("over 25", "comparison:>", "c00")
    assert over["value:t0.1=25"] < -3.0 and over["value:t0.2=25"] < 0 and over["value:t0.1=250"] == -3.0, over


def _two_lists(stock, late, bodies=None, evidence=True, rows=None):
    """The answer to a question of two bounds over PEOPLE (or ``rows``) with the choice answered per list: ``stock``
    and ``late`` each (a word of the option to pick or None for none, its probability). The late list is the one that
    holds the two bounds as two conditions; ``evidence``: whether the late reading holds more than the stock reading, the
    bounds the compared call reads (what each number says is on every list). bodies: each choice call's state and
    question, as sent."""
    import json
    from unittest import mock

    from engine.program import closed
    late_line = "where Age is above 60 and Score is above 240"
    reads = {"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count", "filter": [("Age", 0.5), ("Score", 0.45)]}
    inner = _counting_rule(reads, _compared({"60": OVER, "240": OVER}))

    def rule(name, question, state):
        if name != "reading":
            return inner(name, question, state)
        if bodies is not None:
            bodies.append(json.dumps([state, question], sort_keys=True))
        needle, p = late if _option(question, late_line) is not None else stock
        if needle is None:
            return {NONE: p}
        return {_option(question, needle): p, NONE: round(1.0 - p, 6)}
    with mock.patch.object(closed, "compared_scores", closed.compared_scores if evidence else closed.states_scores):
        return _count_listed("how many people over 60 have a score above 240", PEOPLE if rows is None else rows, rule)[0]


def test_a_decided_stock_answer_is_unmoved_by_late_evidence() -> None:
    """Two lists, stock first (owner, 2026-12-23). Until then every form's candidates entered the one list the choice
    was asked about, and the mark was fitted on the lists before them: on the keep gate of the forms a table's own
    columns invite, 7 of 10 harmful events were another candidate picked on a changed list (four of them in place of
    a right answer already shown as correct) and 2 a mark moved on a program the forms did not change (beat-frontier
    REVIEW2). The stock list is asked first and a decided answer stands: the same answer, reading, list and
    probabilities as with no late evidence, and the stock choice's body holds no late candidate, wherever the
    late choice does not mark another answer of its own the likelier (test_the_likelier_of_two_decided_answers_is_served).
    Its mark and its level stand too where the late choice chooses nothing likely; where it chooses another answer the
    two are weighed (test_two_lists_that_choose_two_answers_stand_against_each_other).
    Negative: an undecided stock answer is where the late list is read (the next test)."""
    above = "where Score is above 240"
    with_bodies, without_bodies = [], []
    plain = _two_lists((above, 0.95), (None, 0.9), without_bodies, evidence=False)
    assert plain.kind == ANSWERED and not plain.late, (plain.kind, plain.mark)
    moved = _two_lists((above, 0.95), ("where Age is above 60 and Score is above 240", 0.9), with_bodies)
    assert moved.late_asked and not moved.late, "the choice was asked on the late list and decided there at a lower mark: the stock answer stands"
    stock_body = [body for body in with_bodies if "where Age is above 60 and Score is above 240" not in body]
    assert len(with_bodies) == 2 and len(stock_body) == 1 and stock_body[0] in without_bodies, "the stock choice's body is the one sent with no late evidence"
    for field in ("program", "rows", "read_as", "mass", "pick", "probabilities"):
        assert getattr(moved, field) == getattr(plain, field), field
    unmoved = _two_lists((above, 0.95), (None, 0.9))
    assert unmoved.late_asked and not unmoved.late and not unmoved.instead
    for field in ("kind", "program", "rows", "read_as", "mass", "mark", "sure", "pick", "runner_up", "listed_read_as", "listed_rows", "listed_answers", "probabilities"):
        assert getattr(unmoved, field) == getattr(plain, field), field
    assert "where Age is above 60 and Score is above 240" not in " ".join(unmoved.listed_read_as), "no late candidate in the stock list"


def test_a_late_answer_is_taken_only_after_an_undecided_stock_choice() -> None:
    """The late answer is served, with its own mark, only where the stock choice did not decide and the late choice
    decides on another program. Each other case keeps the stock answer, its mark and the retry it owes: a late choice
    that decides nothing (its pick under none: the keep gate lost a right answer to the largest of tiny probabilities,
    and a very likely wrong answer its retry to a late mark that only rose to likely wrong), and a late choice that
    decides on the stock answer's own program, where the stock mark stands (a mark crossed a cut on an unchanged
    program ten times on the gate's public sets)."""
    both = "where Age is above 60 and Score is above 240"
    above = "where Score is above 240"
    taken = _two_lists((None, 0.9), (both, 0.99))
    assert taken.late and taken.kind == ANSWERED and taken.rows == ((2,),) and taken.read_as.endswith(both), (taken.kind, taken.read_as)
    assert both in " ".join(taken.listed_read_as), "the served list is the late one"
    stock = _two_lists((None, 0.9), (None, 0.9), evidence=False)
    assert stock.kind == ERRED and not stock.late
    for late in ((None, 0.9), (both, 0.05)):     # the late choice says none; its pick is the largest of tiny probabilities
        kept = _two_lists((None, 0.9), late)
        assert kept.late_asked and not kept.late and kept.kind == ERRED and kept.mark == stock.mark and kept.rows == stock.rows, late
    warned = _two_lists((above, 0.5), (above, 0.99))     # the late list decides on the stock pick's own program
    alone = _two_lists((above, 0.5), (None, 0.9), evidence=False)
    assert alone.kind != ANSWERED, alone.mark
    assert warned.late_asked and not warned.late and warned.mark == alone.mark and warned.kind == alone.kind and warned.program == alone.program


def test_where_no_list_decides_a_likelier_later_answer_is_served() -> None:
    """No choice decided. "In what year did per capita availability of boneless chicken first exceed that of beef" was
    answered 2005 by the stock list, very likely wrong at 0.03, where the late list held the line and its choice gave
    it 0.68: 2010, right, served by no rule since a late answer was taken only where it was decided (fresh dev FD-0169,
    2026-12-25; "what percent of the numbered words end in S" and "which years ended with a loss in the division
    series" the same). The stock answer gives its place to the likelier of the later lists' answers that are only
    likely wrong, with that answer's own mark, list and warning; one that is likely wrong itself too ("customers ranked by
    how many orders they placed": counts in no order at 0.19 over the ranking at 0.56). Contrast: a stock answer as
    likely as the later ones, or likelier, keeps its place. Negative: a later answer that is very likely wrong too
    leaves the stock answer, and so does one that no choice was asked for."""
    both, above, own = ("where Age is above 60 and Score is above 240", "where Score is above 240", "where Score is above the average of Score")
    stock = _two_lists((None, 0.9), (None, 0.9), evidence=False)
    taken = _two_lists((None, 0.9), (both, 0.55))
    assert stock.kind == ERRED and taken.late and taken.kind == WARNED and taken.rows == ((2,),) and taken.read_as.endswith(both) and taken.mark > stock.mark, (taken.kind, taken.mark, taken.read_as)
    assert both in " ".join(taken.listed_read_as), "the served list is the late one"
    # the likelier of two later ones, from either list
    kinds = _three_lists((None, 0.9), (both, 0.45), (own, 0.55))
    late = _three_lists((None, 0.9), (both, 0.55), (own, 0.45))
    assert kinds.kinds and kinds.kind == WARNED and kinds.read_as.endswith(own), (kinds.kind, kinds.mark, kinds.read_as)
    assert late.late and late.kind == WARNED and late.read_as.endswith(both), (late.kind, late.mark, late.read_as)
    # the stock answer is likely wrong itself: the likelier of the two
    plain = _two_lists((above, 0.45), (None, 0.9), evidence=False)
    likelier = _two_lists((above, 0.45), (both, 0.55))
    assert plain.kind == WARNED and likelier.late and likelier.kind == WARNED and likelier.read_as.endswith(both) and likelier.mark > plain.mark, (plain.kind, likelier.read_as)
    # contrast: it is the likelier
    plain = _two_lists((above, 0.55), (None, 0.9), evidence=False)
    kept = _two_lists((above, 0.55), (both, 0.45))
    assert plain.kind == WARNED and not kept.late and (kept.kind, kept.mark, kept.read_as, kept.rows) == (plain.kind, plain.mark, plain.read_as, plain.rows), (plain.kind, kept.read_as)
    # negative: the later answer is very likely wrong too
    low = _two_lists((None, 0.9), (both, 0.05))
    assert low.late_asked and not low.late and (low.kind, low.mark, low.rows) == (stock.kind, stock.mark, stock.rows)


# PEOPLE with the scores of all but two lines a hundredth: the two lines over 60 with a score above 240 are the two
# with one at all, so the late list's form and the stock list's return one answer
PEOPLE_ALIKE = [PEOPLE[0]] + [row if row[1] > 60 and row[2] > 240 else [row[0], row[1], row[2] / 100, *row[3:]] for row in PEOPLE[1:]]


def test_the_likelier_of_two_decided_answers_is_served() -> None:
    """Both choices decided. "How many players have an age greater than 21 and less than 28" was served 8,326 with no
    warning, the stock list's "Age is between 21 and 28", where 6,310 is right: the late list held "above 21 and below
    28" and its choice decided on it at a higher mark, but a decided stock answer stood whatever the late choice said
    (the generated sweep, 2026-12-23: of 862 questions the one list and the two lists were both asked, the two lists
    lost 16 the one list had right, 14 of them with no warning, and won one: bounds that leave out an end, and yes-or-no
    comparisons of two averages among them). Where both decide, the late answer is served if it is another answer,
    of a form the stock list does not hold, and the engine marks it the likelier of the two. The stock list, its
    choice's body and its own decision are as they were, and no call is added: the late choice is asked in the same
    round already. Contrast, the same two lists: a late mark no higher than the stock's leaves the stock answer.
    Negative: a late choice that decides on a program the stock list holds, or on a form of its own that returns the
    stock answer, leaves the stock answer, its reading and its mark."""
    both, above = "where Age is above 60 and Score is above 240", "where Score is above 240"
    bodies, plain_bodies = [], []
    plain = _two_lists((above, 0.95), (None, 0.9), plain_bodies, evidence=False)
    taken = _two_lists((above, 0.95), (both, 0.99), bodies)
    assert plain.kind == ANSWERED and plain.rows == ((5,),) and not plain.late
    assert taken.late and taken.kind == ANSWERED and taken.rows == ((2,),) and taken.read_as.endswith(both), (taken.kind, taken.read_as, taken.mark)
    assert _two_lists((None, 0.9), (both, 0.99)).mark > plain.mark > taken.mark, "the late list marks its answer the likelier, and the stock list's stands against it"
    assert both in " ".join(taken.listed_read_as), "the served list is the late one"
    stock_body = [body for body in bodies if both not in body]
    assert len(bodies) == 2 and len(stock_body) == 1 and stock_body[0] in plain_bodies, "the stock choice's body is as before, and no choice is added"
    # contrast: the late choice decides on its own form at no higher a mark
    for late in ((both, 0.95), (both, 0.9)):
        kept = _two_lists((above, 0.95), late)
        assert kept.late_asked and not kept.late and (kept.rows, kept.read_as) == (plain.rows, plain.read_as) and kept.mark < plain.mark, late
    # negative: the late choice decides, likelier, on a program the stock list holds
    held = _two_lists((above, 0.95), (above, 0.99))
    assert held.late_asked and not held.late and (held.rows, held.mark, held.read_as) == (plain.rows, plain.mark, plain.read_as)
    # negative: its own form returns the stock answer; the stock reading and mark stand
    alone = _two_lists((above, 0.95), (None, 0.9), evidence=False, rows=PEOPLE_ALIKE)
    same = _two_lists((above, 0.95), (both, 0.99), rows=PEOPLE_ALIKE)
    assert alone.kind == ANSWERED and alone.rows == ((2,),) and both in " ".join(same.late_read_as), (alone.kind, alone.rows)
    assert same.late_asked and not same.late and same.read_as.endswith(above) and (same.rows, same.mark) == (alone.rows, alone.mark), (same.late, same.read_as)


def _three_lists(stock, late, kinds, bodies=None, read=True):
    """The answer to a question of two bounds over PEOPLE with the choice answered per list: ``stock``, ``late`` and
    ``kinds`` each (a word of the option to pick or None for none, its probability). The late list is the one that
    holds the two bounds as two conditions, the kinds list the one that holds a column above its own average; ``read``:
    whether the kinds call reads that kind at all. bodies: each choice call's state and question, as sent."""
    import json
    late_line, kinds_line = "where Age is above 60 and Score is above 240", "above the average of"
    reads = {"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count", "filter": [("Age", 0.5), ("Score", 0.45)]}
    inner = _counting_rule(reads, _compared({"60": OVER, "240": OVER}))

    def rule(name, question, state):
        if name == "own_figure":
            return {"o00": 0.9, NONE: 0.05} if read else {NONE: 0.9}
        if name != "reading":
            return inner(name, question, state)
        if bodies is not None:
            bodies.append(json.dumps([state, question], sort_keys=True))
        needle, p = kinds if _option(question, kinds_line) is not None else late if _option(question, late_line) is not None else stock
        if needle is None:
            return {NONE: p}
        return {_option(question, needle): p, NONE: round(1.0 - p, 6)}
    return _count_listed("how many people over 60 have a score above 240", PEOPLE, rule)[0]


def test_a_kinds_answer_is_taken_where_neither_earlier_choice_decided() -> None:
    """Three lists, each asked in order: the kinds list holds the forms the kinds call reads among the late list's
    programs, and its answer is served where neither the stock choice nor the late one decided and its own choice
    decides on a form of its own (or where it is the likelier of decided answers: the next test). Entered on the late
    list, a kind's forms took every place of it: "which three states each had more than one million enrollees" lost
    the answer the late list had decided, to fifty kept-groups forms with no plain filter among them (fresh dev,
    2026-12-23). A decided stock answer and a decided late answer stand where the kinds choice marks no other answer
    the likelier, each field and each choice body the same as with no kind read; a kinds choice that decides nothing,
    or decides on a program an earlier list held, leaves the stock answer, its mark and the retry it owes."""
    both, above, own = "where Age is above 60 and Score is above 240", "where Score is above 240", "where Score is above the average of Score"
    taken = _three_lists((None, 0.9), (None, 0.9), (own, 0.99))
    assert taken.kinds and not taken.late and taken.kind == ANSWERED and taken.rows == ((2,),) and taken.read_as.endswith(own), (taken.kind, taken.read_as)
    assert own in " ".join(taken.listed_read_as) and both in " ".join(taken.listed_read_as), "the served list is the kinds one: its own forms among the late list's"
    assert own not in " ".join(taken.late_read_as), "no form of the kinds list on the late list"
    # a decided stock answer stands, the same in every field as with no kind read, and so do both earlier bodies
    with_bodies, without_bodies = [], []
    plain = _three_lists((above, 0.95), (None, 0.9), (None, 0.9), without_bodies, read=False)
    moved = _three_lists((above, 0.95), (None, 0.9), (own, 0.9), with_bodies)
    unmoved = _three_lists((above, 0.95), (None, 0.9), (None, 0.9))
    assert plain.kind == ANSWERED and not plain.kinds_asked and moved.kinds_asked and not moved.kinds and unmoved.kinds_asked and not unmoved.kinds
    for field in ("program", "rows", "read_as", "mass", "pick", "probabilities", "late", "late_asked", "late_probabilities", "late_read_as", "late_rows"):
        assert getattr(moved, field) == getattr(plain, field), field
    for field in ("kind", "program", "rows", "read_as", "mass", "mark", "sure", "pick", "runner_up", "listed_read_as", "listed_rows", "listed_answers", "probabilities",
                  "late", "late_asked", "late_probabilities", "late_read_as", "late_rows"):
        assert getattr(unmoved, field) == getattr(plain, field), field
    earlier = [body for body in with_bodies if "above the average of" not in body]
    assert len(with_bodies) == 3 and len(without_bodies) == 2 and sorted(earlier) == sorted(without_bodies), "the stock choice's body and the late one's are those sent with no kind read"
    # a decided late answer stands too
    late = _three_lists((None, 0.9), (both, 0.99), (own, 0.99))
    assert late.late and not late.kinds and late.kinds_asked and late.read_as.endswith(both), (late.kind, late.read_as)
    assert late.mark == _two_lists((None, 0.9), (both, 0.99)).mark, "with the mark the late list gave it"
    # a late choice that decides on the stock pick itself has decided: the stock answer stands, and no kinds answer
    same = _three_lists((above, 0.5), (above, 0.99), (own, 0.99))
    alone = _two_lists((above, 0.5), (above, 0.99))
    assert same.kinds_asked and not same.kinds and not same.late and alone.kind != ANSWERED and same.read_as.endswith(above), (same.kind, same.read_as)
    assert (same.kind, same.mark, same.rows, same.pick) == (alone.kind, alone.mark, alone.rows, alone.pick), "the stock answer and its mark, as with two lists"
    # the kinds choice says none, picks the largest of tiny probabilities, or decides on a program an earlier list held
    stock = _three_lists((None, 0.9), (None, 0.9), (None, 0.9), read=False)
    assert stock.kind == ERRED and not stock.kinds_asked
    for kinds in ((None, 0.9), (own, 0.05), (both, 0.99), (above, 0.99)):
        kept = _three_lists((None, 0.9), (None, 0.9), kinds)
        assert kept.kinds_asked and not kept.kinds and not kept.late and kept.kind == ERRED and kept.mark == stock.mark and kept.rows == stock.rows, kinds



def test_the_likeliest_of_three_decided_answers_is_served() -> None:
    """An earlier choice decided, and the kinds choice decided too. "Are there any duplicate names" (Airbnb) was served
    False, likely correct, by whether every name is its own (the stock list's "the number of different name is the
    number of lines"), where the kinds choice had decided, at 0.996, whether any name is on more than one line: True,
    right. A kinds answer was served only where neither earlier choice decided (the generated sweep, 2026-12-24: 13 of
    the 25 questions of whether any value repeats, over 13 training tables, were wrong with no warning so, each right
    by the kinds answer). Where an earlier answer is decided, the kinds answer is served if it is another answer, of a
    form neither earlier list holds, and the engine marks it the likelier, as a late answer is served over a stock one
    (test_the_likelier_of_two_decided_answers_is_served). No list, body or call is added: the kinds choice is asked in
    the same round already. Contrast: a kinds mark no higher leaves the decided answer, the stock list's or the late
    list's. Negative: a kinds choice that decides, likelier, on a program an earlier list holds, or on a form of its
    own that returns the decided answer, leaves that answer, its reading and its mark."""
    both, above, own, ages = ("where Age is above 60 and Score is above 240", "where Score is above 240",
                              "where Score is above the average of Score", "where Age is above the average of Age")
    plain = _three_lists((above, 0.95), (None, 0.9), (None, 0.9), read=False)
    taken = _three_lists((above, 0.95), (None, 0.9), (own, 0.99))
    assert plain.kind == ANSWERED and plain.rows == ((5,),) and not plain.kinds
    assert taken.kinds and not taken.late and taken.kind == ANSWERED and taken.rows == ((2,),) and taken.read_as.endswith(own), (taken.kinds, taken.read_as, taken.mark)
    assert _three_lists((None, 0.9), (None, 0.9), (own, 0.99)).mark > plain.mark > taken.mark, "marked the likelier by its own list, the stock list's answer standing against it"
    # over a decided late answer too, where the kinds answer is another
    late = _two_lists((None, 0.9), (both, 0.95))
    over_late = _three_lists((None, 0.9), (both, 0.95), (ages, 0.99))
    assert late.late and late.kind == ANSWERED and late.rows == ((2,),)
    assert over_late.kinds and not over_late.late and over_late.read_as.endswith(ages) and over_late.rows != late.rows, (over_late.kinds, over_late.read_as, over_late.rows)
    # contrast: a kinds mark no higher
    for kinds in ((own, 0.95), (own, 0.9)):
        kept = _three_lists((above, 0.95), (None, 0.9), kinds)
        assert kept.kinds_asked and not kept.kinds and (kept.rows, kept.read_as) == (plain.rows, plain.read_as) and kept.mark < plain.mark, kinds
    kept = _three_lists((None, 0.9), (both, 0.95), (ages, 0.95))
    assert kept.kinds_asked and kept.late and not kept.kinds and (kept.rows, kept.read_as) == (late.rows, late.read_as) and kept.mark < late.mark
    # negative: a program an earlier list holds, and a form of its own that counts the decided answer's two lines
    for kinds, moved in (((above, 0.99), False), ((both, 0.99), True)):
        held = _three_lists((above, 0.95), (None, 0.9), kinds)
        assert held.kinds_asked and not held.kinds and (held.rows, held.read_as) == (plain.rows, plain.read_as) and (held.mark < plain.mark if moved else held.mark == plain.mark), kinds
    same = _three_lists((None, 0.9), (both, 0.95), (own, 0.99))
    assert same.kinds_asked and same.late and not same.kinds and (same.rows, same.mark, same.read_as) == (late.rows, late.mark, late.read_as)

def test_two_lists_that_choose_two_answers_stand_against_each_other() -> None:
    """Each list's choice is marked on its own list, and where two of them choose two answers one is wrong. "Over
    three-quarters of all unincorporated businesses in 2013, how many percent followed by enterprises defined by a BI?"
    was answered 0.1, likely correct at 0.959, where the stock list had chosen 19.4, right, at 0.951 (HiTab's find set,
    2026-12-27: of the 17 answers there whose lists differ 15 are wrong, 6 of them given with no warning). The answer
    served keeps its place and its mark is its probability among the two, at the best mark a list gave each, as between
    two layouts (_likeliest); the other's reading is named beside it as what the question may mean instead. Contrast: the
    same answer from both lists, however each shows it, and another that is very likely wrong itself, move nothing.
    Negative: an answer that is not decided keeps its own mark, so no more answers are retried."""
    from engine.program.answer import _differ
    both, above, own = "where Age is above 60 and Score is above 240", "where Score is above 240", "where Score is above the average of Score"
    alone = _two_lists((above, 0.95), (None, 0.9), evidence=False)
    against = _two_lists((above, 0.95), (both, 0.95))
    assert alone.kind == ANSWERED and against.kind == WARNED and not against.late, (alone.mark, against.mark)
    assert (against.rows, against.read_as) == (alone.rows, alone.read_as) and 0.4 < against.mark < 0.6
    assert against.runner_up == len(alone.listed_read_as) and against.listed_read_as[against.runner_up].endswith(both) and against.listed_rows[against.runner_up] == ((2,),)
    three = _three_lists((above, 0.95), (both, 0.95), (own, 0.95))
    assert three.kind == WARNED and [one.rows for one in three.instead] == [((2,),)] and three.mark == against.mark, "one answer of two lists stands against it once"
    # two lists that chose one answer: the kinds one is held against the better mark of the two, and stands against it
    twice = _three_lists((above, 0.95), (above, 0.99), (own, 0.97))
    assert twice.kind == ANSWERED and not twice.kinds and twice.rows == alone.rows and [round(one.mark, 2) for one in twice.instead] == [0.97], (twice.kind, twice.mark, twice.read_as)
    once = _three_lists((above, 0.95), (None, 0.9), (own, 0.97))
    assert once.kinds and once.rows == ((2,),) and once.mark < twice.mark, (once.kind, once.mark, once.read_as)
    # contrast: the lists give one answer, or the other is very likely wrong
    alike = _two_lists((above, 0.95), (both, 0.95), rows=PEOPLE_ALIKE)
    assert alike.kind == ANSWERED and not alike.instead and alike.mark == _two_lists((above, 0.95), (None, 0.9), evidence=False, rows=PEOPLE_ALIKE).mark
    unlikely = _two_lists((above, 0.95), (both, 0.05))
    assert unlikely.late_asked and not unlikely.instead and unlikely.mark == alone.mark
    # negative: not decided
    plain, kept = _two_lists((above, 0.55), (None, 0.9), evidence=False), _two_lists((above, 0.55), (both, 0.45))
    assert plain.kind == WARNED and (kept.kind, kept.mark, kept.runner_up) == (plain.kind, plain.mark, plain.runner_up)
    # what is one answer: a line given twice, a name beside its figure, the same figures side by side or line by line
    for mine, theirs in (((("7", 8.0), ("7", 8.0)), (("7",),)), ((("2024-11", 55.62),), (("November", 55.62),)), (((192.1,),), (("Ontario", 192.1),)),
                         ((("21", "89"),), (("10:15", 89.0), ("9:45", 21.0))), ((("Lee",), ("Day",)), (("Day",), ("Lee",)))):
        assert not _differ(mine, theirs) and not _differ(theirs, mine), (mine, theirs)
    for mine, theirs in ((((18,),), ((17,),)), ((("Lewis", 49),), (("Lewis", 57),)), ((("Friendly",), ("Euro",)), (("Friendly",), ("Euro",), ("Cup",))),
                         ((("True",),), (("False",),)), ((("a", 5.0), ("b", 7.0)), (("a", 5.0), ("b", 7.0), ("c", 2.0))),
                         ((("Ray", 17.5), ("Sue", 35.0)), ((35.0,),))):     # "average minutes per doctor": one figure among the others' is not theirs
        assert _differ(mine, theirs) and _differ(theirs, mine), (mine, theirs)


def test_a_number_with_an_s_glued_on_is_the_ten_numbers_it_begins() -> None:
    """2026-12-22: "how many patients are in their 50s" counted the patients aged 50 (25 where 374 is right): the word
    reader read the number 50 alone. A two-digit number ending in 0 with an s glued on states both ends of the ten
    numbers it begins, and the range question (order call) reads the range between them. Negative: a year written so
    is a period and states no amount, and a plain number states itself alone."""
    from engine.program.words import _numbers, _periods
    read = lambda text: {name.split(":", 1)[1] for name in (lambda out: (_numbers(text, out, True), out)[1])({})}     # noqa: E731
    assert read("how many patients are in their 50s") == {"50", "59"} and read("customers in their 40's") == {"40", "49"}
    assert read("how many of the 50 students passed") == {"50"} and read("a score of 50 seconds") == {"50"}
    assert read("songs from the 1970s") == set(), "a year: a period"
    periods: dict = {}
    _periods("songs from the 1970s", periods)
    assert coordinate(SLOT_PERIOD, "1970") in periods
    rule = _counting_rule({"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Age"},
                          {"number_range": lambda question: {_option(question, "between"): 0.85, NONE: 0.15}, **_compared({"50": AN_END}),
                           "value": lambda question: {_option(question, "'50'"): 0.3, _option(question, "'59'"): 0.3, NONE: 0.3}})
    said, listed = _count_listed("how many people are in their 50s", PEOPLE, rule)
    assert [count for line, count in listed.items() if line.endswith("where Age is between 50 and 59")] == [3], listed     # 52, 59 and 50


def test_two_digits_with_letters_glued_on_are_ten_years_where_the_sheet_holds_such() -> None:
    """"Did he make more films in the 80s than in the 90s?" was read of the figures 80 to 89 and 90 to 99, and no film is of
    such a year (the generated sweep, 2026-12-26). Where the sheet holds years of such ten, in a column of years or of days
    or in its headings laid out by its columns, the question's digits are asked about before anything else, each number by
    itself; held to be the ten years 1980 to 1989 they are written in full, in whatever language ("the '90s", "aus den
    90ern"), which is how every later call reads the question. Contrastive: "in their 50s" of a sheet with no year of the
    fifties asks nothing, and of one that has some, held to be ages, still counts those from 50 to 59; "over 80kg" held to
    be no years is as it was. Negative: left unanswered, or no likelier than not, the question stays as it is written."""
    from engine.program.closed import digits_record, years_meant
    films = [["Film", "Year", "Score"], ["Low Tide", 1978.0, 61.0], ["Salt", 1981.0, 74.0], ["Ember", 1984.0, 88.0], ["The Kiln", 1989.0, 52.0], ["Harbour", 1992.0, 90.0], ["Moss", 1996.0, 47.0], ["Quarry", 2003.0, 83.0]]
    offered = lambda text, *layouts: {written: list(questions[key]["criteria"]) for _state, questions, keys in [digits_record(text, layouts[0], layouts[1:])] for key, written in keys.items()}     # noqa: E731
    of_films, of_ships = _catalog(films), _catalog([["Ship", "Built"], ["Ash", 1875.0], ["Birch", 1893.0], ["Cedar", 1978.0], ["Dell", 1991.0]])
    state, questions, _keys = digits_record("Did he make more films in the 80s than in the '90s?", of_films)
    assert list(state) == ["question", "workbook"] and questions["tens_0"]["criteria"]["y1980"] == "the ten years 1980 to 1989" and "'80s'" in questions["tens_0"]["instructions"], questions
    assert offered("Did he make more films in the 80s than in the '90s?", of_films) == {"80s": ["y1980", NONE], "'90s": ["y1990", NONE]}
    assert offered("ships of the 80s", of_ships) == {"80s": ["y1880", "y1980", NONE]}, "of either century"
    assert offered("shown in the 80s", _catalog([["Film", "Shown on"], ["Salt", "1978-03-04"], ["Moss", "1984-05-06"], ["Kiln", "1992-07-08"]])) == {"80s": ["y1980", NONE]}, "a column of days"
    _use_fake_reader()
    studios = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook([["Studio", "1979", "1984", "1988", "1991"], ["Ash Films", 2.0, 3.0, 4.0, 1.0], ["Birch Reel", 1.0, 5.0, 2.0, 2.0], ["Cedar Row", 6.0, 1.0, 3.0, 4.0]], name="Studios")))
    made = "how many films did Cedar Row make in the 80s"
    assert offered(made, studios.catalog) == {} and offered(made, studios.catalog, *(way.catalog for way in studios.arranged.values())) == {"80s": ["y1980", NONE]}, "years in the headings: a column of them laid out by column"
    ten = _counting_rule({"form": "agg", "aggregate": "sum", "answer_type": "number"}, {"tens_0": lambda asked: {"y1980": 0.95}, "stated_period": lambda asked: {option: 0.9 for option, text in asked["criteria"].items() if text.startswith("the ten years 1980")}})
    transport = FakeTransport(lambda name, asked, state: {NONE: 0.6} if name == "reading" else ten(name, asked, state))     # no reading decided: every layout is read
    _with_transport(transport, lambda: answer(made, studios, RequestTables(studios.catalog)))
    assert 'the total of Cedar Row on "Studios by column" where Year is from 1980 to 1989 -> answer: 4.0' in [line for _body, lines in _choice_bodies(transport) for line in lines], "1984 and 1988"
    for text, tens, read in (("films of the '80s", 80, "films of the 1980s"), ("the 80's films", 80, "the 1980's films"), ("Filme aus den 90ern", 90, "Filme aus den 1990ern"), ("Filme der 90er Jahre", 90, "Filme der 1990er Jahre"), ("films of the 70s", 70, "films of the 1970s")):
        keys = digits_record(text, of_films)[2]
        held = lambda share, tens=tens, keys=keys, text=text: years_meant(text, {"tens_0": {f"y19{tens}": share, NONE: round(1 - share, 2)}}, keys)     # noqa: E731
        assert (held(0.9), held(0.5), held(0.1), years_meant(text, {}, keys)) == (read, text, text, text), (text, held(0.9), held(0.5))
    assert [offered(text, of_films) for text in ("films in the 50s", "films of the 1980s", "80 films", "a score of 80", "Low Tide of 1978")] == [{}] * 5 and offered("how many people are in their 50s", _catalog(PEOPLE)) == {}

    # each at its own place: the first was written in full twice, "the 191980s", and the wrong one of two (2026-12-27)
    for text, tens, read in (("More hits in the 80s than flops in the 80s?", (0.9, 0.9), "More hits in the 1980s than flops in the 1980s?"), ("How many that scored in the 80s are of the 80s?", (0.1, 0.9), "How many that scored in the 80s are of the 1980s?")):
        assert years_meant(text, {f"tens_{at}": {"y1980": share, NONE: round(1 - share, 2)} for at, share in enumerate(tens)}, digits_record(text, of_films)[2]) == read, text

    question, reads = "Did he make more films in the 80s than in the 90s?", {"form": "check", "quantifier": "versus", "aggregate": "count", "answer_type": "yes_no", "comparison": ">", "filter": "Year"}
    both = lambda asked: {option: 0.45 for option, text in asked["criteria"].items() if text.startswith(("the ten years 1980", "the ten years 1990"))}     # noqa: E731
    line = 'whether the number of lines on "Films" where Year is from 1980 to 1989 is above the number of lines on "Films" where Year is from 1990 to 1999'
    for tens, read in (((0.95, 0.95), question.replace("80s", "1980s").replace("90s", "1990s")), ((0.5, 0.5), question), ((), question)):
        more = {"stated_period": both, **{f"tens_{at}": lambda asked, share=share: {option: share if option != NONE else 1 - share for option in asked["criteria"]} for at, share in enumerate(tens)}}
        said, listed, transport = _all_listed(question, films, _counting_rule(reads, more), name="Films")
        first, *others = transport.bodies
        assert list(first["questions"]) == ["tens_0", "tens_1"] and not any(name.startswith("tens_") for body in others for name in body["questions"]), "asked once, before all else"
        states = [json.loads(body["input"][len("STATE:\n"):]) for body in others]
        assert {held["question"] for held in states if "question" in held} == {read}, (tens, {held.get("question") for held in states})
        assert (listed.get(line) == (("True",),) and said.rows == (("True",),) and said.read_as == line) if read != question else not any("1980 to 1989" in held for held in listed), (tens, said.read_as, list(listed)[:3])

    # ages, on a sheet that holds years of the fifties too, and a weight on one of the eighties
    born = [["Name", "Born", "Age"], ["Ann Lee", 1951.0, 65.0], ["Bo Ray", 1957.0, 61.0], ["Cy Abbot", 1964.0, 52.0], ["Di Moss", 1957.0, 59.0], ["Ed Lane", 1966.0, 50.0], ["Gus Low", 1967.0, 49.0]]
    counted = {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Age"}
    ages = {"tens_0": lambda asked: {NONE: 0.95}, "number_range": lambda asked: {_option(asked, "between"): 0.85, NONE: 0.15}, **_compared({"50": AN_END}), "value": lambda asked: {_option(asked, "'50'"): 0.3, _option(asked, "'59'"): 0.3, NONE: 0.3}}
    _said, listed, transport = _all_listed("how many people are in their 50s", born, _counting_rule(counted, ages), name="People")
    assert "tens_0" in transport.bodies[0]["questions"] and listed.get('the number of lines on "People" where Age is between 50 and 59') == ((3,),), list(listed)[:4]
    crates = [["Crate", "Packed", "Weight"], ["Anvils", 1984.0, 95.0], ["Bolts", 1991.0, 62.0], ["Copper", 1987.0, 81.0], ["Drills", 1979.0, 40.0]]
    _said, listed, transport = _all_listed("how many crates are over 80kg", crates, _counting_rule({**counted, "filter": "Weight", "comparison": ">"}, {"tens_0": lambda asked: {NONE: 0.95}, **_compared({"80": OVER})}), name="Crates")
    assert "tens_0" in transport.bodies[0]["questions"] and listed.get('the number of lines on "Crates" where Weight is above 80') == ((2,),), list(listed)[:4]


COLD_DAYS = [["Day", "Temp"], ["2024-01-01", -7.0], ["2024-01-02", -3.0], ["2024-01-03", 2.0], ["2024-01-04", -12.5], ["2024-01-05", 0.0], ["2024-01-06", 4.5]]


def test_a_number_with_a_minus_sign_is_read_below_zero() -> None:
    """2026-12-24: "does every patient have a pregnancies over -1" read no number at all (the minus sign's hyphen hid its
    digits) and answered No by whether every line holds 1, and "colder than −5" read 5 (the generated sweep's second
    round: 11 of 15 questions about every line with a bound below zero wrong). The late reading reads a number written
    with a minus sign below zero, and the late list builds its conditions and checks. Contrast: the stock reading keeps
    the digits as written. Negative: a range's second end, a hyphenated word and a number's own hyphen state no number
    below zero: "ages 18-30" ends at 30 (the stock reading holds its first end alone)."""
    from engine.program.semantics import fold
    from engine.program.words import _numbers, restated
    read = lambda text, late=True: {name.split(":", 1)[1] for name in (lambda out: (_numbers(fold(text), out, late), out)[1])({})}     # noqa: E731
    assert read("does every patient have a pregnancies over -1") == {"-1"} and read("does every patient have a pregnancies over -1", late=False) == set()
    assert read("days colder than \u22125") == {"-5"} and read("days colder than \u22125", late=False) == {"5"}
    assert read("a balance of -$1,200") == {"-1200"} and read("between -3 and +3") == {"-3", "3"}
    assert read("ages 18-30") == {"18", "30"} and read("ages 18-30", late=False) == {"18"} and read("the top-5 players") == set() and read("covid-19 cases") == set() and read("5 - 3") == {"3", "5"}
    catalog = Catalog.from_model(compile_workbook(_workbook()))
    assert restated("over -1", catalog) and restated("ages 18-30", catalog) and not any(restated(text, catalog) for text in ("over 2,000", "the top-5 players", "covid-19 cases"))
    rule = _counting_rule({"form": "agg", "aggregate": "count", "comparison": "<", "answer_type": "count", "filter": "Temp"}, _compared({"-5": UNDER, "5": UNDER}))
    said, listed = _count_listed("how many days had a temp below -5", COLD_DAYS, rule, name="Days")
    assert said.late_asked, "the late reading reads another number than the stock reading"
    assert [count for line, count in listed.items() if line.endswith("where Temp is below -5")] == [2], listed     # -7 and -12.5
    # both choices decide, and the late one at the higher mark: its answer is served (the likelier of two decided answers)
    assert said.late and said.rows == ((2,),) and said.read_as == 'the number of lines on "Days" where Temp is below -5', said.read_as
    said, listed = _count_listed("how many days had a temp below 5", COLD_DAYS, rule, name="Days")
    assert [count for line, count in listed.items() if line.endswith("where Temp is below 5")] == [6] and not any("-5" in line for line in listed), listed


def test_a_question_writes_its_numbers_as_its_sheet_does() -> None:
    """"Mehr als 1.000 Stück" kept every article of more than one piece (a made-up price list, 2026-12-25). Of a sheet that
    writes its own numbers with a comma before the decimals ("1.200" pieces at "2,50") each number of the question written
    so is read so: 1.000 and 1.200 pieces, 7,50 for one; and of one that parts its thousands by dots or spaces, those
    (Catalog.number_marks). Of any other sheet a number is where it can be no decimal, two dots or an apostrophe; one dot
    with three digits after it is asked about (test_a_number_with_one_dot_is_asked_about) and else stands before decimals.
    Contrastive: there "1.200" is 1.2 and "7,50" stays as written. Negative: a comma between thousands, a day, a time and
    a version are no number written so, on either sheet, nor is what a cell holds as a text."""
    from engine.program.semantics import in_points
    prices = [["Artikel", "Menge", "Preis"], ["Schrauben", "1.200", "2,50"], ["Muttern", "900", "8,75"], ["Dübel", "2.000", "6,20"], ["Haken", "5", "12,40"], ["Nägel", "750", "7,50"], ["Bolzen", "1.000", "3,10"]]
    plain = [["Item", "Pieces", "Price"], *([name, float(count.replace(".", "")), float(price.replace(",", "."))] for name, count, price in prices[1:])]
    cities = [["Stadt", "Einwohner"], ["Köln", "1.084.831"], ["Essen", "582.415"], ["Bonn", "331.885"], ["Berlin", "3.677.472"], ["Hamburg", "1.892.122"]]
    autos = [["Auto", "Przebieg"], ["Fiat", "18 520"], ["Opel", "145 000"], ["Skoda", "92 310"], ["Ford", "7 450"]]
    marks = [_catalog(rows).number_marks for rows in (prices, plain, ROWS, cities, autos)]
    assert marks == [{",", "."}, frozenset(), frozenset(), {"."}, {" "}], marks
    for text, by_commas, by_none in (("mehr als 1.000 Stück", "mehr als 1000 Stück", "mehr als 1.000 Stück"), ("über 900.000", "über 900000", "über 900.000"), ("1.234.567 Euro", "1234567 Euro", "1234567 Euro"),
                                     ("mehr als 1.200 Stück", "mehr als 1200 Stück", "mehr als 1.200 Stück"), ("zwischen 2,50 und 7,50", "zwischen 2.50 und 7.50", "zwischen 2,50 und 7,50"), ("1.234,56", "1234.56", "1.234,56"),
                                     ("über 1'234'567", "über 1234567", "über 1234567"), *((same, same, same) for same in ("10,000 people", "1,234.5", "am 1.10.2024", "um 7.30", "version 1.2.3", "2024"))):
        assert (in_points(text, {",", "."}), in_points(text, ())) == (by_commas, by_none), (text, in_points(text, {",", "."}), in_points(text, ()))
    assert in_points("ponad 18 500 km", {" "}) == "ponad 18500 km" and in_points("ponad 18 500 km", ()) == "ponad 18 500 km" and in_points("over 10 000 km", ()) == "over 10000 km"
    assert in_points("more than 1.000 kg", (), thousands={"1.000"}) == "more than 1000 kg", "what the question itself means so"
    assert in_points("who has 600 123 456", (), written=lambda figure: figure == "600 123 456") == "who has 600 123 456", "a telephone number a cell holds"
    assert (in_points("over CHF10'000", (), {"chf"}), in_points("above Rs.500", ()), in_points("the B12", ())) == ("over CHF 10000", "above Rs. 500", "the B12")
    for question, rows, column, bound, count in (("wie viele Artikel haben mehr als 1.000 Stück", prices, "Menge", "1000", 2), ("wie viele Artikel haben mehr als 1.200 Stück", prices, "Menge", "1200", 1),
                                                 ("wie viele Artikel kosten mehr als 7,50", prices, "Preis", "7.5", 2), ("wie viele Städte haben mehr als 900.000 Einwohner", cities, "Einwohner", "900000", 3),
                                                 ("ile aut ma przebieg ponad 18 500 km", autos, "Przebieg", "18500", 3), ("how many items have more than 1.200 pieces", plain, "Pieces", "1.2", 6)):
        rule = _counting_rule({"form": "agg", "aggregate": "count", "answer_type": "count", "filter": column}, _compared({bound.split(".")[0]: OVER}))
        _said, listed = _count_listed(question, rows, rule, name="Lager")
        assert listed.get(f'the number of lines on "Lager" where {column} is above {bound}') == count, (question, column, listed)


def test_a_number_with_one_dot_is_asked_about() -> None:
    """"How many samples weigh more than 1.000 kg?" was none of five, very likely correct: the three noughts after the dot
    were taken for a thousand (the review of 2026-12-26). The sheet's own cells do not say, so the call asks, before all
    others, which the question means: a thousand pieces in German, one kilogram in English. Contrastive: of a sheet that
    writes its own numbers with commas or dots, and of a question without such a number, nothing is asked. Negative: left
    unanswered, the dot stands before decimals; of two such numbers each is asked of by itself."""
    from engine.program.closed import digits_record, thousands_meant
    samples = [["Sample", "Weight (kg)"], ["a", 1.2], ["b", 0.85], ["c", 2.4], ["d", 0.9], ["e", 1.05]]
    pieces = [["Artikel", "Stück", "Preis"], ["Schrauben", 1200.0, 2.5], ["Muttern", 900.0, 8.75], ["Dübel", 2000.0, 6.2], ["Haken", 5.0, 12.4]]
    written = [["Artikel", "Menge", "Preis"], ["Schrauben", "1.200", "2,50"], ["Muttern", "900", "8,75"], ["Dübel", "2.000", "6,20"], ["Haken", "5", "12,40"], ["Nägel", "750", "7,50"]]
    state, questions, figures = digits_record("between 1.000 kg and 2.500 kg, or 1.000", _catalog(samples))
    assert figures == {"dots_0": "1.000", "dots_1": "2.500"} and list(questions["dots_0"]["criteria"]) == ["thousands", "decimals"] and list(state) == ["question", "workbook"], (figures, questions)
    assert questions["dots_1"]["criteria"] == {"thousands": "2500: the dot parts the thousands", "decimals": "2.5: the dot stands before the decimals"}
    assert thousands_meant({"dots_0": {"thousands": 0.9}, "dots_1": {"thousands": 0.4}}, figures) == {"1.000"} and thousands_meant({}, figures) == frozenset()
    assert [digits_record(text, _catalog(rows)) for rows, text in ((written, "mehr als 1.000 Stück"), (samples, "more than 1.5 kg"), (samples, "more than 1.000.000 kg"))] == [({}, {}, {})] * 3
    for rows, text, column, means, line, count in ((samples, "how many samples weigh more than 1.000 kg", "Weight", {"thousands": 0.05, "decimals": 0.95}, "Weight (kg) is above 1", 3),
                                                   (pieces, "wie viele Artikel haben mehr als 1.000 Stück", "Stück", {"thousands": 0.95, "decimals": 0.05}, "Stück is above 1000", 2),
                                                   (samples, "how many samples weigh more than 1.000 kg", "Weight", {}, "Weight (kg) is above 1", 3)):
        rule = _counting_rule({"form": "agg", "aggregate": "count", "answer_type": "count", "filter": column}, {"dots_0": lambda _question, means=means: means, **_compared({"1": OVER, "1000": OVER})})
        _said, listed, transport = _all_listed(text, rows, rule, name="Lager")
        asked = [body for body in transport.bodies if "dots_0" in body["questions"]]
        assert listed.get(f'the number of lines on "Lager" where {line}') == ((count,),) and transport.bodies[0] is asked[0] and len(asked) == 1, (text, means, list(listed)[:4])


PIEZAS = [["Artículo", "Piezas", "Peso"], ["Tornillos", 1200.0, 2.4], ["Tuercas", 900.0, 1.1], ["Tacos", 2000.0, 6.2], ["Ganchos", 5.0, 2.7], ["Clavos", 2600.0, 0.4]]
FIRMS = [["Betrieb", "Umsatz (CHF)", "Mitarbeiter"], ["Alpha", "1'234'567", "12"], ["Beta", "9'300", "8"], ["Gamma", "98'500", "3"], ["Delta", "2'050'000", "40"], ["Epsilon", "7'200", "2"]]
AUTA = [["Auto", "Przebieg", "Cena"], ["Fiat", "18 520", "7,50"], ["Opel", "145 000", "9,25"], ["Skoda", "92 310", "11,00"], ["Ford", "7 450", "3,75"]]
WARES = [["Item", "Price (Rs)", "Sold", "Ask"], ["Pen", 20.0, 900.0, "600 123 456"], ["Bag", 1200.0, 45.0, "by post"], ["Lamp", 650.0, 80.0, "front desk"], ["Rug", 14300.0, 7.0, "by post"], ["Cup", 500.0, 60.0, "the owner"], ["Fan", 10000.0, 3.0, "front desk"]]


def _numbers_asked(transport):
    """The numbers the compared call of an answer was asked of, in the question's order."""
    return [question["instructions"].split("the number ", 1)[1].split(". ", 1)[0] for body in transport.bodies for name, question in sorted(body["questions"].items()) if name.startswith("compared_") and name != "compared_word"]


def test_a_dotted_number_is_what_its_question_means_in_any_language() -> None:
    """"Cuántos artículos tienen más de 1.000 piezas" is of a thousand pieces and "how many articles weigh more than
    1.000 kg" of one kilogram: with the dot read one way for every question, one of the two was always wrong (made-up
    sheets, 2026-12-26). The dots call is asked of each such number of the question by itself, before anything else, and
    every later call reads the question with its numbers so: 1000 and 2500 pieces, two kilograms and a half, and both in
    one question. Contrastive: a sheet that writes its own numbers with a comma before the decimals says it, and nothing is
    asked. Negative: the dot of a number the call holds as likely one as the other, or leaves out, stands before decimals."""
    counted = {"form": "agg", "aggregate": "count", "answer_type": "count"}
    parts, stands, either = {"thousands": 0.95, "decimals": 0.05}, {"thousands": 0.05, "decimals": 0.95}, {"thousands": 0.5, "decimals": 0.5}
    for question, column, dots, says, numbers, line, count in (
            ("cuántos artículos tienen más de 1.000 piezas", "Piezas", [parts], {"1000": OVER}, ["1000"], "Piezas is above 1000", 3), ("wie viele Artikel haben mehr als 1.200 Stück", "Piezas", [parts], {"1200": OVER}, ["1200"], "Piezas is above 1200", 2),
            ("how many articles weigh more than 1.000 kg", "Peso", [stands], {"1": OVER}, ["1"], "Peso is above 1", 4), ("how many articles weigh more than 2.500 kg", "Peso", [stands], {"2": OVER}, ["2.5"], "Peso is above 2.5", 2),
            ("cuántos artículos tienen entre 1.000 y 2.500 piezas", "Piezas", [parts, parts], {"1000": AN_END, "2500": AN_END}, ["1000", "2500"], "Piezas is between 1000 and 2500", 2),
            ("de los pedidos de más de 1.000 piezas, cuántos artículos pesan más de 2.500 kg", "Peso", [parts, stands], {"2": OVER}, ["1000", "2.5"], "Peso is above 2.5", 2),
            ("how many articles weigh more than 2.500 kg", "Peso", [either], {"2": OVER}, ["2.5"], "Peso is above 2.5", 2), ("how many articles weigh more than 2.500 kg", "Peso", [{}], {"2": OVER}, ["2.5"], "Peso is above 2.5", 2)):
        more = {**{f"dots_{at}": lambda _question, means=means: means for at, means in enumerate(dots)}, "number_range": _said_so("b00") if " entre " in question else (lambda asked: {NONE: 0.9}), **_compared(says)}
        _said, listed, transport = _all_listed(question, PIEZAS, _counting_rule({**counted, "filter": column}, more), name="Lager")
        first, *others = transport.bodies
        assert list(first["questions"]) == [f"dots_{at}" for at in range(len(dots))] and not [body for body in others if "dots_0" in body["questions"]], (question, list(first["questions"]))
        assert _numbers_asked(transport) == numbers and listed.get(f'the number of lines on "Lager" where {line}') == ((count,),), (question, dots, _numbers_asked(transport), list(listed)[:4])
        read = question
        for number, means in zip([number for number in ("1.000", "1.200", "2.500") if number in question], dots):
            read = read.replace(number, number.replace(".", "")) if means is parts else read
        states = [json.loads(body["input"][len("STATE:\n"):]) for body in others]
        assert {state["question"] for state in states if "question" in state} == {read}, (question, "as every later call reads it", {state.get("question") for state in states})
    _said, listed, transport = _all_listed("ile aut ma przebieg ponad 18.520 km", AUTA, _counting_rule({**counted, "filter": "Przebieg"}, _compared({"18520": OVER})), name="Auta")
    assert not [body for body in transport.bodies if "dots_0" in body["questions"]] and _numbers_asked(transport) == ["18520"], _numbers_asked(transport)
    assert listed.get('the number of lines on "Auta" where Przebieg is above 18520') == ((2,),), list(listed)[:4]


def test_a_number_written_as_its_country_writes_it_bounds_its_column() -> None:
    """"Wie viele Betriebe haben mehr als CHF10'000 Umsatz" stated no number at all, "how many items cost above Rs.500"
    neither, and "how many cost over 10 000" was of 10 (made-up sheets, 2026-12-26). Each is read before the question is
    (Catalog.in_points): by the marks the sheet's own cells write their numbers with, "18 520" and "7,50", and on any
    sheet where they can be no number else, "10 000", "1'234'567", with the letters of a currency, or of a unit the sheet
    names, apart from the figure. Contrastive: on a sheet that writes none so, "18 520" is two numbers and "7,50" as well.
    Negative: a telephone number a cell holds as a text is that text, not a number, and letters that are no unit keep
    their digits."""
    counted = {"form": "agg", "aggregate": "count", "answer_type": "count"}
    for question, rows, column, says, number, count in (
            ("wie viele Betriebe haben mehr als CHF10'000 Umsatz", FIRMS, "Umsatz (CHF)", OVER, "10000", 3), ("wie viele Betriebe haben über 1'234'567 Umsatz", FIRMS, "Umsatz (CHF)", OVER, "1234567", 1),
            ("ile aut ma przebieg ponad 18 520 km", AUTA, "Przebieg", OVER, "18520", 2), ("ile aut kosztuje ponad 7,50", AUTA, "Cena", OVER, "7.5", 2),
            ("how many items cost above Rs.500", WARES, "Price (Rs)", OVER, "500", 4), ("how many items cost above Rs500", WARES, "Price (Rs)", OVER, "500", 4), ("how many items cost 10 000 or more", WARES, "Price (Rs)", OR_MORE, "10000", 2)):
        _said, listed, transport = _all_listed(question, rows, _counting_rule({**counted, "filter": column.partition(" ")[0]}, _compared({number.partition(".")[0]: says})), name="Lager")
        line = f'the number of lines on "Lager" where {column} is {"above" if says is OVER else "at least"} {number}'
        assert _numbers_asked(transport) == [number] and listed.get(line) == ((count,),), (question, _numbers_asked(transport), list(listed)[:4])
    top = {"form": "rank", "entity": "line", "direction": "highest", "measure": "Sold", "shown": "Item", "answer_type": "name"}
    _said, listed, transport = _all_listed("the top5 items by pieces sold", WARES, _counting_rule(top, _compared({"5": HOW_MANY})), name="Wares")
    assert _numbers_asked(transport) == ["5"] and [item for item, _sold in listed.get('Item of the 5 lines with the highest Sold on "Wares"', ())] == ["Pen", "Lamp", "Cup", "Bag", "Rug"], list(listed)[:4]
    for rows, question, read in ((WARES, "items above 18 520 or 7,50", "items above 18 520 or 7,50"), (AUTA, "ponad 18 520 lub 7,50", "ponad 18520 lub 7.50"), (WARES, "what is asked of 600 123 456", "what is asked of 600 123 456"),
                                 (PIEZAS, "cost over 600 123 456", "cost over 600123456"), (PIEZAS, "above Rs500 or model B12", "above Rs500 or model B12"), (WARES, "above Rs500 or model B12", "above Rs 500 or model B12")):
        assert _catalog(rows).in_points(question) == read, (question, _catalog(rows).in_points(question))


def test_a_time_by_the_twelve_hour_clock_is_the_time_a_cell_writes() -> None:
    """2026-12-22: "how many sales were made after 6 pm" read the amount 6 and kept every line above 0:06 (1,000 where
    279 is right). A time with am or pm is the hour and minutes a time cell writes (18:00), which a column of times
    reads as 18 * 60 (semantics.duration_seconds). On the hour it is the hour too, which a column of whole hours holds
    (the outside review of 2026-12-24: "after 6 pm" of hours 0 to 23 kept none). Negative: a number with no am or pm is its amount."""
    from engine.program.words import _numbers
    read = lambda text: {name.split(":", 1)[1] for name in (lambda out: (_numbers(text, out, True), out)[1])({})}     # noqa: E731
    assert read("sales made after 6 pm") == {"1080", "18"} and read("before 6:30 p.m.") == {"1110"} and read("by 11am") == {"660", "11"}
    assert read("at 12 am") == {"0"} and read("at 12pm") == {"720", "12"} and read("after 6:00PM".lower()) == {"1080", "18"}
    assert read("more than 6 pms") == {"6"} and read("over 6 sales") == {"6"} and read("13 pm") == {"13"}, "no clock time"
    rule = _counting_rule({"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count", "filter": "Seen"})
    said, listed = _count_listed("how many people were seen after 6 pm", PEOPLE, rule)
    assert [count for line, count in listed.items() if line.endswith("where Seen is above 18:00")] == [2], listed     # 18:30 and 21:05


def test_days_of_the_week_are_a_period_of_any_week() -> None:
    """2026-12-22: "how many sales were made on weekends" counted every line: nothing read a day of the week. The
    weekday call asks, of a workbook holding days, which days of the week the question restricts a date to; they join
    as a period of any week and the decoder builds the date condition, beside the column's own period. Negative: no day
    of the week likelier than none adds nothing, and a workbook holding no day is not asked."""
    from engine.program.closed import weekday_record, weekday_scores
    assert weekday_record("how many on weekends", _catalog([["Name", "Amount"], ["a", 1.0], ["b", 2.0], ["c", 3.0]])) == ({}, {})
    # a column of salaries reads as serial days; it is no date to ask a day of the week of (the review of 2026-12-23)
    assert weekday_record("how many on weekends", _catalog([["Name", "Salary"], ["a", 30000.0], ["b", 45000.0], ["c", 52000.0], ["d", 21000.0]])) == ({}, {})
    state, questions = weekday_record("how many on weekends", _catalog(PEOPLE))
    assert state == {"question": "how many on weekends"} and list(questions) == ["weekday"] and NONE in questions["weekday"]["criteria"]
    assert weekday_scores({}, {"d67": 0.9, NONE: 0.05}) == {coordinate(SLOT_PERIOD, "w67"): W * (math.log(0.9) - math.log(0.05))}
    assert weekday_scores({"x": 1.0}, {"d67": 0.2, NONE: 0.7}) == {"x": 1.0} and weekday_scores({"x": 1.0}, None) == {"x": 1.0}
    weekend = lambda question: {_option(question, "weekend"): 0.9, NONE: 0.05}     # noqa: E731
    rule = _counting_rule({"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Joined"}, {"weekday": weekend})
    said, listed = _count_listed("how many people joined on a weekend", PEOPLE, rule)
    assert [count for line, count in listed.items() if line.endswith("Joined falls on a Saturday or Sunday")] == [5], listed     # 6, 7 Jan, 10 Feb, 2, 3 Mar 2024
    both = _counting_rule({"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Joined", "stated_period": "month 01"}, {"weekday": weekend})
    said, listed = _count_listed("how many people joined on a weekend in January", PEOPLE, both)
    assert [count for line, count in listed.items() if line.endswith("where Joined falls in January and Joined falls on a Saturday or Sunday")] == [2], listed
    none = _counting_rule({"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Joined"})
    said, listed = _count_listed("how many people joined", PEOPLE, none)
    assert not any("falls on" in line for line in listed), listed


def test_a_part_of_a_text_is_a_condition_the_question_states() -> None:
    """2026-12-22: "how many foods have names starting with A" counted every line, and "how many songs have love in the
    title" the two songs named exactly "love": the language holds a text's beginning, end and inside (Contains and its
    anchor) and no reading proposed an anchored one, nor a text inside longer cells where some cell is exactly it. The
    part call asks which way the question keeps rows by a part of a text and which of its spans is the part. Negative:
    no way likelier than none, or no span, adds nothing; a column no cell of which holds the span that way gains none."""
    from engine.program.closed import part_record, part_scores
    from engine.program.names import ENDS
    catalog = _catalog(PEOPLE)
    state, questions, spans = part_record("names starting with A", catalog)
    assert state == {"question": "names starting with A"} and sorted(questions) == ["part_text", "text_part"] and "A" in spans.values()
    assert part_record("", catalog) == ({}, {}, {})
    key = next(key for key, span in spans.items() if span == "A")
    begins = part_scores({}, spans, {"text_part": {"p00": 0.9, NONE: 0.05}, "part_text": {key: 0.8, NONE: 0.1}}, catalog)
    assert begins == {coordinate(SLOT_CONTAINS, "t0.0", "a", STARTS): round(W * (math.log(0.8) - math.log(0.1)), 4)}, begins     # Ann Lee, Al Hart
    assert part_scores({"x": 1.0}, spans, {"text_part": {"p00": 0.1, NONE: 0.8}, "part_text": {key: 0.8, NONE: 0.1}}, catalog) == {"x": 1.0}
    assert part_scores({"x": 1.0}, spans, {"text_part": {"p00": 0.9, NONE: 0.05}, "part_text": {key: 0.05, NONE: 0.9}}, catalog) == {"x": 1.0}
    assert part_scores({"x": 1.0}, spans, None, catalog) == {"x": 1.0}
    ends = part_scores({}, {"w000": "Lee"}, {"text_part": {"p01": 0.9, NONE: 0.05}, "part_text": {"w000": 0.9, NONE: 0.05}}, catalog)
    assert list(ends) == [coordinate(SLOT_CONTAINS, "t0.0", "lee", ENDS)], ends
    inside = part_scores({}, {"w000": "ab"}, {"text_part": {"p02": 0.9, NONE: 0.05}, "part_text": {"w000": 0.9, NONE: 0.05}}, catalog)
    assert list(inside) == [coordinate(SLOT_CONTAINS, "t0.0", "ab")], inside     # Cy Abbot, Fay Abel
    more = {"text_part": lambda question: {"p00": 0.9, NONE: 0.05},
            "part_text": lambda question: {next(key for key, span in question["criteria"].items() if span == "A"): 0.9, NONE: 0.05}}
    rule = _counting_rule({"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Name"}, more)
    said, listed = _count_listed("how many people have names starting with A", PEOPLE, rule)
    assert [count for line, count in listed.items() if line.endswith('Name starts with "a"')] == [2], listed
    # a letter that folds as a word of the question folds is its own option (2026-12-24: "how many players have a name
    # starting with the letter A" offered the article of "have a name" alone, and the call chose "letter A"); two
    # spans folding alike are one text, at the likelier's term. Negative: the said call's spans stay folded
    _state, _questions, lettered = part_record("how many people have a name starting with the letter A", catalog)
    article, letter = (next(key for key, span in lettered.items() if span == wanted) for wanted in ("a", "A"))
    assert said_spans("have a name starting with A") == ["have", "a", "name", "starting", "with", "have a", "a name", "name starting", "starting with", "with A",
                                                         "have a name", "a name starting", "name starting with", "starting with A"]
    both = part_scores({}, lettered, {"text_part": {"p00": 0.9, NONE: 0.05}, "part_text": {letter: 0.8, article: 0.2, NONE: 0.1}}, catalog)
    assert both == {coordinate(SLOT_CONTAINS, "t0.0", "a", STARTS): round(W * (math.log(0.8) - math.log(0.1)), 4)}, both
    rule = _counting_rule({"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Name"},
                          {"text_part": lambda question: {"p00": 0.9, NONE: 0.05},
                           "part_text": lambda question: {next(key for key, span in question["criteria"].items() if span == "A"): 0.9, NONE: 0.05}})
    said, listed = _count_listed("how many people have a name starting with the letter A", PEOPLE, rule)
    assert [count for line, count in listed.items() if line.endswith('Name starts with "a"')] == [2], listed


ACTS = [["Tour", "Acts", "Year"], ["t1", "Queen, Abba and Kiss", 1979.0], ["t2", "Abba, Kiss and Queen", 1980.0], ["t3", "Kiss, Queen and Abba", 1981.0], ["t4", "Hall and Oates, Queen and Abba", 1983.0],
        ["t5", "Queen, Kiss and Hall and Oates", 1984.0], ["t6", "Abba and Queen", 1980.0], ["t7", "Hall and Oates", 1985.0]]


def test_an_item_a_question_names_is_an_option_by_its_own_name() -> None:
    """"How many tours had Queen?" over cells that list acts ("Queen, Abba and Kiss") named none of the values offered, each a
    whole cell, and every tour was counted (review, 2026-12-26). The lists call asks too which item of a listing column the
    question names, each by its own name, "Hall and Oates" whole, those the question writes most of first and one that two
    tabs list once; the one it holds likelier than none is a condition of the later lists, on the cells that list it.
    Contrastive: "Java" is told from "JavaScript" by the column's mark, while "R" beside "Word" in lists joined by a sign
    is told by neither mark nor letters, and is left to the sheet laid out by its items. Negative: a question that names no
    item gets no condition, the stock list is what it was, and a workbook with no listing column is asked nothing."""
    from engine.program.closed import ITEMS_OFFERED, item_options, item_scores, lists_record
    tours = _catalog(ACTS, name="Tours")
    names = lambda question, catalog: [text for text, _columns, _item in item_options(question, catalog).values()]     # noqa: E731
    state, questions, named = lists_record("how many tours had Queen", tours)
    assert names("how many tours had Queen", tours)[0] == 'Acts lists "Queen"' and sorted(names("how many tours had Queen", tours)) == [f'Acts lists "{act}"' for act in ("Abba", "Hall and Oates", "Kiss", "Queen")], named
    assert questions["item"]["criteria"] == {**{option: text for option, (text, _columns, _item) in named.items()}, NONE: "none of these"} and state["columns whose cells list several items"][0]["header"] == "Acts"
    assert names("which years did hall and oates play", tours)[0] == 'Acts lists "Hall and Oates"' and item_options("how many tours had Queen", tours)["t000"] == ('Acts lists "Queen"', ("t0.1",), "queen")
    both = item_options("how many tours had Queen", _catalog(ACTS, name="Old", more=[{"name": "New", "rows": [["Date", "Hall", "Acts"], ["a", "Elm", "Queen, Cher"], ["b", "Oak", "Cher"], ["c", "Fir", "Abba, Queen"], ["d", "Ash", "Cher, Queen, Abba"]]}]))
    assert [columns for text, columns, _item in both.values() if text in ('Acts lists "Queen"', 'Acts lists "Cher"')] == [("t0.1", "t1.2"), ("t1.2",)], both
    assert lists_record("how many tours were in 1980", _catalog([[row[0], row[2]] for row in ACTS])) == ({}, {}, {})
    # of a long column the items the question writes a word of
    stars = [f"Star {'ABCDEFGHIJ'[at // 10]}{at % 10}" for at in range(ITEMS_OFFERED + 5)]
    long = _catalog([["Film", "Cast"], *[[f"f{at}", ", ".join((stars[at], stars[at - 1], stars[at - 2])[:1 + at % 3])] for at in range(len(stars))]])
    assert long.tables[0].list_columns == (1,) and names("which films had B7 in them", long) == ['Cast lists "Star B7"'] and names("which films are the longest", long) == []
    assert len(names("which films had a star", long)) == ITEMS_OFFERED
    # what the call says of an item on the reading
    said = {option: 0.9 if text == 'Acts lists "Queen"' else 0.0 for option, (text, _columns, _item) in named.items()}
    odds = round(W * (math.log(0.9) - math.log(0.05)), 4)
    assert item_scores({"form:agg": 1.0}, named, {"item": {**said, NONE: 0.05}}, tours) == {"form:agg": 1.0, coordinate(SLOT_CONTAINS, "t0.1", "queen"): odds}
    assert item_scores({coordinate(SLOT_CONTAINS, "t0.1", "queen"): 9.0}, named, {"item": {**said, NONE: 0.05}}, tours) == {coordinate(SLOT_CONTAINS, "t0.1", "queen"): 9.0}, "what the reading holds higher stays"
    assert item_scores({}, named, {"item": {**{option: share / 9 for option, share in said.items()}, NONE: 0.9}}, tours) == {} == item_scores({}, named, {}, tours)

    # through the whole answer
    def lines(question, rows, header, item=None, *, name="Tours", load=None):
        """({line of the later lists: its count}, whether some choice was asked of a list without the item) of a count."""
        of = lambda asked: {next(option for option, text in asked["criteria"].items() if text == f'{header} lists "{item}"'): 0.9, NONE: 0.05}     # noqa: E731
        _use_fake_reader()
        prepared = _as_it_lies(_with_transport(FakeTransport(load or (lambda *a: {})), lambda: prepare(_workbook(rows, name=name))))
        transport = FakeTransport(_counting_rule({"form": "agg", "aggregate": "count", "filter": header, "answer_type": "count"}, {"item": of} if item else None))
        said = _with_transport(transport, lambda: answer(question, prepared, RequestTables(prepared.catalog)))
        counts = {line: held[0][0] for line, held in (*zip(said.late_read_as, said.late_rows), *zip(said.kinds_read_as, said.kinds_rows)) if line.startswith("the number of lines on") and " and " not in line.split(" where ")[-1].replace("hall and oates", "")}
        return counts, any(not any(f'{header} holds "' in line or f'{header} lists "' in line for line in offered) for _body, offered in _choice_bodies(transport))
    for item, count in (("Queen", 6), ("Hall and Oates", 3)):
        counts, unmoved = lines(f"how many tours had {item}", ACTS, "Acts", item)
        assert counts.get(f'the number of lines on "Tours" where Acts holds "{item.lower()}"') == count and (unmoved or item != "Queen"), (item, counts, unmoved)     # a cell that is "Hall and Oates" alone names it to every list
    counts, _unmoved = lines("how many tours were there", ACTS, "Acts")
    assert counts.get('the number of lines on "Tours"') == 7 and not any("holds" in line or "lists" in line for line in counts), counts
    known = [["Name", "Skills"], ["Ana", "Java; SQL"], ["Ben", "JavaScript"], ["Cy", "Java; JavaScript"], ["Di", "Python; Java"], ["Ed", "SQL; Python"], ["Flo", "Java"]]
    counts, _unmoved = lines("how many people know Java", known, "Skills", "Java", name="Staff")
    assert counts.get('the number of lines on "Staff" where Skills lists "java"') == 4, counts
    # lists the loading reads by several signs
    typed = [["Name", "Skills"], ["Ann", "Python, SQL and Excel"], ["Ben", "Excel and Word"], ["Cy", "Python & R"], ["Di", "SQL, Python, Tableau"]]
    as_lists = lambda name, asked, state: {"list": 0.97} if set(asked["criteria"]) == {"list", "one"} else {}     # noqa: E731
    counts, _unmoved = lines("how many people know Python", typed, "Skills", "Python", name="Staff", load=as_lists)
    assert counts.get('the number of lines on "Staff" where Skills holds "python"') == 3, counts
    skills = _with_transport(FakeTransport(as_lists), lambda: prepare(_workbook(typed, name="Staff"))).catalog
    options = {item: option for option, (_text, _columns, item) in item_options("who knows R or Word", skills).items()}
    assert list(options)[:2] == ["r", "word"] and set(options) == {"python", "sql", "excel", "word", "r", "tableau"}, options
    of = lambda item: item_scores({}, item_options("who knows R or Word", skills), {"item": {options[item]: 0.9, NONE: 0.05}}, skills)     # noqa: E731
    assert of("r") == {} and of("word") == {coordinate(SLOT_CONTAINS, "t0.1", "word"): odds}, (of("r"), of("word"))


def test_a_part_named_by_a_word_for_a_sign_or_written_in_a_numbers_digits_is_a_condition() -> None:
    """"How many handles contain an underscore?" names a sign that its own words do not write, so the part call had no such
    option and every handle was counted; "which customers have a ZIP starting with 0" asks it of a column of numbers, which
    the call never reached (review, 2026-12-26). The call offers after the question's words the signs some cells of a text
    column hold and others do not, those of most columns first, and what it reads joins a number column too, by the cells
    as they are written, where the reading holds that the question keeps rows by it. Contrastive: a sign that every cell
    holds, or that the question writes itself, is not offered; a number column the question does not restrict keeps no
    line. Negative: a sheet whose texts hold no sign is offered none, and no more than PART_SIGNS_MOST ever are."""
    from engine.program.closed import PART_SIGNS_MOST, cell_signs, part_record, part_scores
    from engine.program.names import ENDS
    handles = [["Name", "Handle", "Repo", "Email", "ZIP"], ["Ann", "ann_lee", "my_app", "ann@a.org", "02139"], ["Bo", "bo.ray", "tools", "bo@a.org", "10005"], ["Cy", "cy_fox", "site2", "cy-f@a.org", "00501"],
               ["Di", "diorr", "api_v", "di@b.org", "94105"], ["Ed", "edpoe", "docs", "ed@b.org", "60601"]]
    catalog, question = _catalog(handles, name="Users"), "how many handles contain an underscore"
    assert cell_signs(catalog, question) == ["_", "-", "."] and cell_signs(catalog, "how many handles contain _") == ["-", "."], cell_signs(catalog, question)
    _state, questions, spans = part_record(question, catalog)
    words = said_spans(question, written=True)
    assert list(spans.values()) == [*words, "_", "-", "."] and questions["part_text"]["criteria"] == {**spans, NONE: "none"} and "underscore" in words
    plain = _catalog([["Name", "City", "Left at"], ["Ann", "Lima", -3.5], ["Bo", "Quito", 7.25], ["Cy", "Lima", 1.5]])
    assert cell_signs(plain, question) == [] and list(part_record("how many people live in Lima", plain)[2].values()) == said_spans("how many people live in Lima", written=True)
    many = _catalog([["Code", "Note"], *[[f"a{sign}b", f"n{at}"] for at, sign in enumerate("!#$%*+-./:;<=>?@^_|~")]])
    assert len(cell_signs(many, question)) == PART_SIGNS_MOST < 20
    read = lambda scores, way, text: part_scores(scores, {"w000": text}, {"text_part": {way: 0.9, NONE: 0.05}, "part_text": {"w000": 0.9, NONE: 0.05}}, catalog)     # noqa: E731
    odds, asks = round(W * (math.log(0.9) - math.log(0.05)), 4), {"filter:t0.4": 1.0}
    assert catalog.tables[0].columns[4].kind == "number" and read(asks, "p00", "0") == {**asks, coordinate(SLOT_CONTAINS, "t0.4", "0", STARTS): odds} and read(asks, "p01", "5") == {**asks, coordinate(SLOT_CONTAINS, "t0.4", "5", ENDS): odds}
    assert read({}, "p00", "0") == {} == read({}, "p01", "5") and read({"filter:t0.4": -1.0}, "p01", "5") == {"filter:t0.4": -1.0} and read(asks, "p00", "7") == asks, "not restricted, or no such cell"
    assert read({}, "p02", "_") == {coordinate(SLOT_CONTAINS, "t0.1", "_"): odds, coordinate(SLOT_CONTAINS, "t0.2", "_"): odds}

    def counted(question, header, way, text):
        more = {"text_part": lambda asked: {way: 0.9, NONE: 0.05}, "part_text": lambda asked: {next(key for key, span in asked["criteria"].items() if span == text): 0.9, NONE: 0.05}}
        return _count_listed(question, handles, _counting_rule({"form": "agg", "aggregate": "count", "answer_type": "count", "filter": header}, more), name="Users")[1]
    for question, header, way, text, line, count in ((question, "Handle", "p02", "_", 'Handle holds "_"', 2), ("how many users have a ZIP starting with 0", "ZIP", "p00", "0", 'ZIP starts with "0"', 2),
                                                     ("how many users have a ZIP that ends in 5", "ZIP", "p01", "5", 'ZIP ends with "5"', 2), ("how many users have a ZIP with 10 in it", "ZIP", "p02", "10", 'ZIP holds "10"', 2)):
        listed = counted(question, header, way, text)
        assert listed.get(f'the number of lines on "Users" where {line}') == count, (question, dict(list(listed.items())[:6]))


VISITS = [["Shop", "City", "Day", "Spend", "Member", "Trial"],
          ["Acme", "Austin", "2026-01-05", 5.0, "yes", "no"], ["Acme", "Dallas", "2026-01-06", 7.0, "no", "no"],
          ["Bolt", "Mobile", "2026-01-12", 4.0, "no", "yes"], ["Crux", "Topeka", "2026-01-07", 9.0, "no", "no"],
          ["Bolt", "Selma", "2026-01-13", 2.0, "yes", "yes"], ["Acme", "Waco", "2026-01-19", 1.0, "no", "no"],
          ["Dune", "Akron", "2026-01-08", 4.0, "no", "no"]]


def _late_lines(said):
    """The read-as lines of the last list the choice was asked on: the kinds list (a form of it stands in it alone),
    else the late list (a late form stands in it and in the kinds list), else the one list there is."""
    return said.kinds_read_as if said.kinds_asked else said.late_read_as if said.late_asked else said.listed_read_as


def _late_rows(said):
    """The rows of _late_lines's list, line for line."""
    return said.kinds_rows if said.kinds_asked else said.late_rows if said.late_asked else said.listed_rows


def _choice_bodies(transport):
    """Each choice call a transport was sent: (its state and question as sent, the lines it offers)."""
    return [(json.dumps([body["input"], body["questions"]], sort_keys=True), tuple(body["questions"]["reading"]["criteria"].values()))
            for body in transport.bodies if "reading" in body["questions"]]


def _all_listed(question, rows, rule, name="Visits", more=()):
    """(the answer, {read-as line: its rows}, the transport) of ``question`` over ``rows``, and the tabs ``more``,
    through the whole path: every reading of the late list where the choice was asked on it, else of the one list."""
    _use_fake_reader()
    prepared = _as_it_lies(_with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(rows, name=name, more=more))))
    transport = FakeTransport(rule)
    said = _with_transport(transport, lambda: answer(question, prepared, RequestTables(prepared.catalog)))
    return said, dict(zip(_late_lines(said), _late_rows(said))), transport


def test_the_absence_call_reads_the_table_the_things_have_no_line_in() -> None:
    """The generated sweep over linked tabs, 2026-12-25: "how many customers has never ordered anything from us" was
    answered 0, "which cities don't have a single Thai restaurant" with nearly every city, "has every customer ordered
    something at least once" yes: 9 of 9 such questions wrong. The reading names both tables and no slot of it says in
    which one the lines are missing. A call of its own beside the reading call asks it, each table an option by its tab
    and its headers, and its answer joins the kinds list's reading alone: absent:<table>, and the question's one
    negation spent on it, no blank, no other value, no count of the one line it denies, no check of none held against
    it. Contrastive: with none likelier the reading is as it was, and no list holds an absence. Negative: a number the
    question says more of ("more than one"), or writes in digits, stays a number."""
    from engine.program.closed import W, absence_record, absence_scores
    makers = [["Maker", "Land", "Staff"], ["Alder", "Norway", 5.0], ["Birch", "Japan", 7.0], ["Cedar", "Japan", 1.0], ["Dune", "Chile", 3.0], ["Elm", "Peru", 8.0]]
    buyers = ({"name": "Buyers", "rows": [["Buyer", "Land", "Since"], ["Ash", "Norway", 2019.0], ["Bay", "Norway", 2020.0], ["Cove", "Peru", 2021.0], ["Dell", "Spain", 2018.0]]},)
    question = "in which lands do we have makers but not a single buyer"
    catalog = _catalog(makers, name="Makers", more=buyers)
    state, questions, tables = absence_record(question, catalog)
    first, second = (table.id for table in catalog.tables)
    assert state == {"question": question} and list(questions) == ["absence"] and tables == {"a00": first, "a01": second}
    assert questions["absence"]["criteria"] == {"a00": "Makers: Maker, Land, Staff", "a01": "Buyers: Buyer, Land, Since", NONE: "no such absence"}
    scores = {"blank:blank": 2.0, "blank:filled": 1.0, "comparison:!=": 2.5, "comparison:!=@1": 2.0, "number:1": 3.0, "number:3": 1.5, "quantifier:no": -9.0, "quantifier:any": 2.0, "shown:t0.1": 4.0}
    likely = {"a01": 0.9, "a00": 0.01, NONE: 0.09}
    read = absence_scores(scores, tables, likely, question, catalog)
    assert abs(read.pop(f"absent:{second}") - W * math.log(10.0)) < 1e-3 and f"absent:{first}" not in read
    assert read == {**scores, "blank:blank": 0.0, "comparison:!=": 0.0, "comparison:!=@1": 0.0, "number:1": 0.0, "quantifier:no": 0.0}, read
    assert absence_scores(scores, tables, {"a01": 0.05, "a00": 0.05, NONE: 0.9}, question, catalog) == scores == absence_scores(scores, tables, None, question, catalog)
    assert absence_scores({**scores, "comparison:>": 1.0}, tables, likely, "lands with no buyer of more than one", catalog)["number:1"] == 3.0
    assert absence_scores(scores, tables, likely, "lands with no buyer of 1 item", catalog)["number:1"] == 3.0
    # through the whole path: the kinds list holds the absence, its call sent once beside the others, whose bodies are the same
    line = 'the different Land on "Makers" whose Land no line on "Buyers" holds in Land'
    wanted = {"form": "show", "answer_type": "list", "listing": "every", "shown": [("Land", 0.8)], "table": [("Makers", 0.6), ("Buyers", 0.3)]}
    absent = {"absence": lambda asked: {_option(asked, "Buyers"): 0.9, NONE: 0.05}}
    said, listed, transport = _all_listed(question, makers, _counting_rule(wanted, absent), name="Makers", more=buyers)
    assert said.kinds_asked and listed.get(line) == (("Japan",), ("Chile",)), list(listed)[:4]
    assert line not in said.late_read_as and (said.kinds or line not in said.listed_read_as), "an absence held to no condition on an earlier list"
    assert len([body for body in transport.bodies if "absence" in body["questions"]]) == 1 and all(list(body["questions"]) == ["absence"] for body in transport.bodies if "absence" in body["questions"])
    plain, unread, plain_transport = _all_listed(question, makers, _counting_rule(wanted), name="Makers", more=buyers)
    assert not plain.kinds_asked and not any("no line" in held for held in unread), list(unread)[:4]
    sent = lambda held: sorted(json.dumps(body, sort_keys=True) for body in held.bodies if "reading" not in body["questions"])     # noqa: E731
    assert sent(transport) == sent(plain_transport), "every other call's body is the same whether the absence is read or not"


def test_an_absence_that_finds_nobody_says_so() -> None:
    """"Which customers have never ordered" where every one of them has: the reading was run, found nobody and was left off
    every list, as if it had read nothing (2026-12-26). The kinds list holds it and says that nobody is so. Contrastive: with an order fewer the same words name the one
    without. Negative: neither earlier list holds an absence, and a number of nobody is 0, a figure as any other."""
    from engine.program.closed import NOTHING_SO
    customers = [["Customer", "Town", "Since"], ["Ann", "Rome", 2019.0], ["Bo", "Oslo", 2020.0], ["Cy", "Rome", 2021.0]]
    orders = lambda *buyers: ({"name": "Orders", "rows": [["Order", "Buyer", "Item"], *([f"o{at}", buyer, item] for at, (buyer, item) in enumerate(buyers))]},)     # noqa: E731
    absent = {"absence": lambda asked: {_option(asked, "Orders"): 0.9, NONE: 0.05}}
    names = {"form": "show", "answer_type": "list", "listing": "every", "shown": [("Customer", 0.8)], "table": [("Customers", 0.6), ("Orders", 0.3)]}
    count = {"form": "agg", "aggregate": "count", "answer_type": "count", "table": [("Customers", 0.6), ("Orders", 0.3)]}
    every, but_one = (("Ann", "tea"), ("Bo", "tea"), ("Cy", "milk"), ("Ann", "milk")), (("Ann", "tea"), ("Bo", "tea"), ("Ann", "milk"))
    none = 'whose Customer no line on "Orders" holds in Buyer'
    for question, reads, buyers, line, rows, given in (("which customers have never ordered", names, every, f'the different Customer on "Customers" {none}', (), NOTHING_SO), ("which customers have never ordered", names, but_one, f'the different Customer on "Customers" {none}', (("Cy",),), "Cy"),
                                                       ("how many customers have never ordered", count, every, f'the number of lines on "Customers" {none}', ((0,),), "0")):
        said, _listed, transport = _all_listed(question, customers, _picking(_counting_rule(reads, absent), f"{line} -> answer: {given}"), name="Customers", more=orders(*buyers))
        assert (said.kind, said.read_as, said.rows) == (ANSWERED, line, rows), (question, buyers, said.kind, said.read_as, said.rows)
        lists = _lists_offered(said, transport)
        assert (line, given) in lists["kinds"] and not any("no line on" in held for name in ("stock", "late") for held, _given in lists.get(name, ())), (question, buyers)


def test_the_amount_call_reads_what_a_line_comes_to() -> None:
    """The generated sweep over linked tabs, 2026-12-25: "how much has Trigen spent with us in total, after discounts"
    was answered with the total of Unit Price, and the profit "once you take off the discounts and what they cost us"
    with a total of one column. A call of its own beside the reading call asks what a line comes to and which column
    holds each part of it, over the number columns alone; its answer joins the kinds list's reading alone, as
    line_amount:<amount>=<table>=<the columns in their roles>, on each table whose lines hold them. Contrastive: with
    none likelier the reading is as it was, and every other call's body is the same either way. Negative: a table of
    two plain number columns is asked nothing, a key, a year or a date is no part, and a column whose figures are no
    shares is offered as none."""
    from engine.program.closed import AMOUNTS_OF, W, amount_record, amount_scores
    lines = [["Line", "Item", "Sold in", "Pieces", "Tariff", "Rebate", "Outlay"], ["l1", "pen", 2021, 10, 104.0, 0.25, 102.0], ["l2", "ink", 2022, 5, 120.0, 0.1, 112.0],
             ["l3", "pad", 2021, 2, 150.0, 0.0, 131.0], ["l4", "cap", 2023, 300, 110.0, 0.5, 105.0]]
    items = ({"name": "Items", "rows": [["Item", "Weight", "Box"], ["pen", 1.5, 107], ["ink", 2.5, 231], ["pad", 30.0, 119], ["cap", 8.5, 155]]},)
    question = "what did the pens come to after the rebate"
    catalog = _catalog(lines, name="Lines", more=items)
    first, second = (table.id for table in catalog.tables)
    # the items' weight and box reach the lines through the item, as a key's link records it: one option each, their own
    state, questions, columns = amount_record(question, catalog)
    assert list(questions) == ["line_amount", "amount_units", "amount_price", "amount_share", "amount_cost"]
    assert columns == {"c00": (first, 3), "c01": (first, 4), "c02": (first, 5), "c03": (first, 6), "c04": (second, 1), "c05": (second, 2)}, columns
    assert state == {"question": question, "tables": [{"tab": "Lines", "number columns": ["Pieces", "Tariff", "Rebate", "Outlay"]}, {"tab": "Items", "number columns": ["Weight", "Box"]}]}
    assert questions["amount_price"]["criteria"] == {"c00": "Pieces (Lines)", "c01": "Tariff (Lines)", "c02": "Rebate (Lines)", "c03": "Outlay (Lines)", "c04": "Weight (Items)", "c05": "Box (Items)", NONE: "none"}
    assert questions["amount_share"]["criteria"] == {"c02": "Rebate (Lines)", "c04": "Weight (Items)", NONE: "none"}, "pieces up to 300, tariffs above 100: no shares"
    assert list(questions["line_amount"]["criteria"]) == [*AMOUNTS_OF, NONE]
    # what the answers make of the columns: a likeliest amount, on the table whose lines hold its parts
    sure = lambda option: {option: 0.9, NONE: 0.09}     # noqa: E731
    parts = {"amount_units": sure("c00"), "amount_price": sure("c01"), "amount_share": sure("c02"), "amount_cost": sure("c03")}
    said = lambda amount, **more: {name: score for name, score in amount_scores({"x": 1.0}, columns, {"line_amount": sure(amount), **parts, **more}, catalog).items() if name != "x"}     # noqa: E731
    term = round(W * (math.log(0.9) - math.log(0.09)), 4)
    for amount, name in (("m00", "gross={t}=3,4"), ("m01", "less={t}=3,4,5,"), ("m02", "plus={t}=3,4,5,"), ("m03", "share={t}=3,4,5,"), ("m04", "profit={t}=3,4,,6"), ("m05", "profit={t}=3,4,5,6")):
        assert said(amount) == {f"line_amount:{name.format(t=first)}": term}, (amount, said(amount))
    assert said("m01", amount_units={NONE: 0.9, "c00": 0.05}) == {f"line_amount:less={first}=,4,5,": term}, "the price is the line's own"
    likely = said("m01", amount_price={"c01": 0.6, "c03": 0.3, NONE: 0.05})
    assert likely == {f"line_amount:less={first}=3,4,5,": term, f"line_amount:less={first}=3,6,5,": round(term + round(W * math.log(0.3 / 0.6), 4), 4)}, likely
    # none: where the call says none, where a part is read of no column, where two parts are one column, where no one
    # table's lines hold them all
    assert amount_scores({"x": 1.0}, columns, {"line_amount": {"m01": 0.1, NONE: 0.85}, **parts}, catalog) == {"x": 1.0}
    assert said("m01", amount_share={"c02": 0.1, NONE: 0.9}) == {} == said("m00", amount_price=sure("c00")) == said("m01", amount_share=sure("c04")), said("m01", amount_share=sure("c04"))
    # a column a key puts on the lines from another table is a part of theirs, by its own option
    catalog.identities[(first, 1)] = (second, 0)
    catalog.identities[(first, 6)] = (second, 2)
    assert (second, 2) in amount_record(question, catalog)[2].values() and (first, 6) not in amount_record(question, catalog)[2].values()
    _state, _questions, columns = amount_record(question, catalog)
    box = next(option for option, column in columns.items() if column == (second, 2))
    assert said("m04", amount_cost=sure(box)) == {f"line_amount:profit={first}=3,4,,6": term}, said("m04", amount_cost=sure(box))
    # nothing asked of two plain number columns, nor of three where one is a year; asked of two where one is of fractions
    asked = lambda rows: bool(amount_record(question, _catalog(rows))[1])     # noqa: E731
    assert not asked([row[:5] for row in lines]) and asked([row[:6] for row in lines]) and asked([[row[0], row[4], row[5]] for row in lines]) and not asked([[row[0], row[2], row[5]] for row in lines])
    # through the whole path: the kinds list holds the amount, its call sent once beside the others, whose bodies are the same
    line = 'the total of Pieces times Tariff times (1 minus Rebate) on "Lines"'
    wanted = {"form": "agg", "answer_type": "number", "aggregate": "sum", "measure": [("Tariff", 0.8)], "table": [("Lines", 0.8)]}
    named = {"line_amount": lambda asked: {"m01": 0.9, NONE: 0.05}, **{role: (lambda asked, needle=needle: {_option(asked, needle): 0.9, NONE: 0.05}) for role, needle in
             (("amount_units", "Pieces"), ("amount_price", "Tariff"), ("amount_share", "Rebate"), ("amount_cost", "Outlay"))}}
    answered, listed, transport = _all_listed(question, lines, _counting_rule(wanted, named), name="Lines", more=items)
    assert answered.kinds_asked and abs(float(listed[line][0][0]) - (10 * 78.0 + 5 * 108.0 + 2 * 150.0 + 300 * 55.0)) < 1e-6, list(listed)[:4]
    assert line not in answered.late_read_as and not any("times (1 minus" in held for held in answered.late_read_as), "no line's amount on an earlier list"
    assert len([body for body in transport.bodies if "line_amount" in body["questions"]]) == 1
    plain, unread, plain_transport = _all_listed(question, lines, _counting_rule(wanted), name="Lines", more=items)
    assert not plain.kinds_asked and not any("times (1 minus" in held for held in unread), list(unread)[:4]
    sent = lambda held: sorted(json.dumps(body, sort_keys=True) for body in held.bodies if "reading" not in body["questions"])     # noqa: E731
    assert sent(transport) == sent(plain_transport), "every other call's body is the same whether an amount is read or not"


def test_a_column_and_the_copies_of_it_a_key_puts_on_other_tables_are_read_alike() -> None:
    """"If I take everything they ever ordered and subtract everything they have paid" (the generated sweep over linked
    tabs, 2026-12-25): the customer's name was read as the order lines' alone, the payments' copy of it far below, so
    the contrast of the two tables was listed for another customer first; "customers ranked by how many orders they
    placed" named the customers' own column, and the orders were counted by a bare number. A column and its copies on
    other tables take the highest of what is read of them, on each table the copy read highest or else the nearest.
    Contrastive: a key into the column's own table says another line's fact, so what is read of it stays its own; and
    nothing read below zero is lifted by nothing."""
    from engine.program.closed import copies_alike
    bought = [["Order", "Buyer", "Value"], ["o1", "Ash", 10.0], ["o2", "Bay", 20.0], ["o3", "Ash", 35.0]]
    paid = ({"name": "Payments", "rows": [["Payment", "Payer", "Paid"], ["p1", "Ash", 5.0], ["p2", "Bay", 21.0], ["p3", "Cove", 7.0]]},)
    catalog = _catalog(bought, name="Orders", more=paid)
    first, second = (table.id for table in catalog.tables)
    catalog.identities[(second, 1)] = (first, 1)
    scores = {"form:calc": 2.0, "calc_op:-": 3.0, "calc_op:/": -4.0, f"table:{first}": 1.0, f"table:{second}": 0.5, f"filter:{first}.1": 4.0, f"value:{first}.1=ash": 5.0, f"filter:{second}.1": -10.0, f"measure:{second}.2": 2.0}
    read = copies_alike(scores, catalog)
    assert read == {**scores, f"filter:{second}.1": 4.0, f"value:{second}.1=ash": 5.0}, read
    lifted = copies_alike({f"key:{second}.1": 3.0, f"key:{first}.1": -2.0, f"shown:{first}.1": -1.0}, catalog)
    assert lifted == {f"key:{second}.1": 3.0, f"key:{first}.1": 3.0, f"shown:{first}.1": -1.0}, "the column itself is read as high as its copy; nothing read below zero is lifted"
    boss = [["Name", "Title", "Boss"], ["Ash", "Clerk", "Bay"], ["Bay", "Head", "Cove"], ["Cove", "Chief", ""]]
    staff = _catalog(boss, name="Staff")
    only = staff.tables[0].id
    staff.identities[(only, 2)] = (only, 1)     # the title of whom each reports to, as a key of a table into itself puts it there
    asked = {f"shown:{only}.2": 4.0, f"shown:{only}.1": 0.5}
    assert copies_alike(asked, staff) == asked, "the boss's title is not the clerk's"


def test_the_names_call_reads_whose_name_a_column_holds() -> None:
    """The loading's call about names (closed.names_record, names_read): of each column whose cells may hold a part of a
    person's name whether it holds the first or the last, and, where another tab may point at a line, which column names
    the lines. "Who placed the most orders" was answered with a first name three people share, and "which customer spent
    the most" with "C201" (made-up sheets, 2026-12-25). Positive: the pair is compiled into one column, and where its two
    columns share the naming of the lines between them the whole name has it. Contrastive: a workbook of one tab asks of
    no line's name, and a tab with no column that tells its lines apart is none another tab points at. Negative: an
    answer under its floor names nothing, and a workbook with neither asks nothing."""
    from engine.program.closed import LINE_NAME_FLOOR, PERSON_FLOOR, names_read, names_record
    people = [["ID", "First Name", "Last Name", "City"], [101.0, "Bo", "Day", "Hull"], [102.0, "Ann", "Lee", "York"], [103.0, "Ann", "Lee", "Leeds"], [104.0, "Cy", "Fox", "Hull"]]
    visits = {"name": "Visits", "rows": [["Visit", "Customer", "Paid"], ["v1", 101.0, 5.0], ["v2", 102.0, 7.0], ["v3", 101.0, 9.0]]}
    alone, both = _catalog(people, name="People"), _catalog(people, name="People", more=(visits,))
    state, questions, _keys = names_record(alone)
    assert sorted(questions) == ["person_t0_1", "person_t0_2", "person_t0_3"], questions
    assert state["tables"]["t0"]["columns"]["1"] == {"header": "First Name", "cells": ["Bo", "Ann", "Cy"]}, state
    state, questions, keys = names_record(both)
    assert sorted(questions) == ["line_t0", "line_t1", "person_t0_1", "person_t0_2", "person_t0_3"], sorted(questions)
    assert sorted(questions["line_t0"]["criteria"]) == ["c01", "c02", "c03", NONE] and sorted(questions["line_t1"]["criteria"]) == ["c00", NONE]
    answers = {"person_t0_1": {"first": 0.97}, "person_t0_2": {"last": 0.9}, "person_t0_3": {NONE: 0.99}, "line_t0": {"c01": 0.45, "c02": 0.4, "c03": 0.05}, "line_t1": {NONE: 0.98}}
    assert names_read(answers, keys) == ({"t0": [(2, 3)]}, {"t0": 1}), names_read(answers, keys)     # the sheet's columns, counted from 1
    unsure = {**answers, "person_t0_2": {"last": PERSON_FLOOR - 0.1}, "line_t0": {"c01": LINE_NAME_FLOOR - 0.1, "c02": 0.3}}
    assert names_read(unsure, keys) == ({}, {}) and names_read({}, keys) == ({}, {})
    figures = _catalog([["Year", "Sold"], [2020.0, 5.0], [2021.0, 7.0]], name="Sold")
    assert names_record(figures)[1] == {}
    # through the loading: one call, its answers compiled into a column of whole names that names the lines
    asked = FakeTransport(lambda name, question, state: answers.get(name, {}))
    prepared = _with_transport(asked, lambda: prepare(_workbook(people, name="People", more=(visits,))))
    named = next(table for table in prepared.catalog.tables if table.tab == "People")
    assert named.columns[named.named_by].name == "First Name and Last Name" and named.texts[named.named_by][0] == "Bo Day"
    assert len([body for body in asked.bodies if "line_t0" in body["questions"]]) == 1 and prepared.named == {"t0": 1}


def test_a_gap_reads_one_column_less_the_other_before_how_far_apart_they_are() -> None:
    """"Which community lost the most people from 2011 to 2012": the lines call reads a gap between the two years, and how
    far apart two figures are was raised as high as the one less the other, so the community that changed the least was
    listed first and the fall nowhere (the generated sweep, 2026-12-25). It stands beside the difference, under what
    naming a side of it adds. Contrastive: a gap a call hardly reads raises both alike; negative: a share raises none."""
    from engine.program.closed import APART_BESIDE, pair_scores
    from engine.program.names import FIGURES_APART, MINUS, OVER, SLOT_CALC_LEFT, SLOT_FIGURES
    of = {"t0.1": (5.0, 1.0), "t0.2": (4.0, 6.0)}
    less, apart, over = coordinate(SLOT_ROW_OP, MINUS), coordinate(SLOT_FIGURES, FIGURES_APART), coordinate(SLOT_ROW_OP, OVER)
    read = {}
    pair_scores(read, "gap", 9.0, of)
    assert read[less] == 9.0 and read[apart] == APART_BESIDE < read[coordinate(SLOT_CALC_LEFT, "measure:t0.2")] and over not in read, read
    read = {}
    pair_scores(read, "gap", 0.5, of)
    assert read[less] == read[apart] == 0.5, read
    read = {}
    pair_scores(read, "share", 9.0, of)
    assert read[over] == 9.0 and less not in read and apart not in read, read


def test_the_formula_answer_reads_the_four_row_operators() -> None:
    """2026-12-24: the reading call asks whether a line's figure is computed from two of its columns and by which
    formula, and only the three formulas over 100 were read: the four row operators stood at the stock reading's 0, so
    every list held each pair of the columns a question names under each operator at no cost ("sum of the top 3 host
    listings count" was listed first as the total of host_listings_count times host_total_listings_count). Each formula
    over two columns now reads its operator against none: the API reads a × b at 0.997 for "the total of unit price times
    quantity" and none at 0.995 for "the total of unit price". Peers added across are no formula of two columns (the
    call answers none at 0.98 for twelve months added) and keep an operator of their own, unread. Negative: no answer
    leaves the stock reading's 0, and a percent reads as before."""
    from engine.program.closed import FORMULA_KEYS, PERCENT_FORMULAS, row_formula_scores
    from engine.program.language import Across, Agg, Col, RowArithmetic, coordinates
    from engine.program.names import ACROSS_OP, MINUS, OVER, PLUS, SUM, TIMES
    percent = tuple(FORMULA_KEYS[formula] for formula in PERCENT_FORMULAS)
    term = lambda p, none: round(W * (math.log(max(p, P_FLOOR)) - math.log(none)), 4)     # noqa: E731
    read = row_formula_scores({"x": 1.0}, percent, {FORMULA_KEYS["a × b"]: 0.8, NONE: 0.1})
    assert read[coordinate(SLOT_ROW_OP, TIMES)] == term(0.8, 0.1) > 0 and read["x"] == 1.0, read
    assert all(read[coordinate(SLOT_ROW_OP, op)] == term(0.0, 0.1) < 0 for op in (MINUS, PLUS, OVER)), read
    assert read[coordinate(SLOT_ROW_OP, PERCENT_OP)] == term(0.0, 0.1) and coordinate(SLOT_ROW_OP, ACROSS_OP) not in read, read
    assert row_formula_scores({"x": 1.0}, percent, None) == {"x": 1.0}
    shared = row_formula_scores({}, percent, {FORMULA_KEYS["a × b ÷ 100"]: 0.6, FORMULA_KEYS["a − a × b ÷ 100"]: 0.2, NONE: 0.1})
    assert shared[coordinate(SLOT_ROW_OP, PERCENT_OP)] == term(0.8, 0.1), "a percent: the three formulas over 100 summed"
    across = Agg(SUM, Across((Col("t0", 1), Col("t0", 2), Col("t0", 3))), "t0")
    assert coordinate(SLOT_ROW_OP, ACROSS_OP) in coordinates(across) and coordinate(SLOT_ROW_OP, PLUS) not in coordinates(across)
    assert coordinate(SLOT_ROW_OP, PLUS) in coordinates(Agg(SUM, RowArithmetic(Col("t0", 1), PLUS, Col("t0", 2)), "t0"))
    # through the path: the two columns a question names, under the formula the call reads, and under none
    sales = [["Item", "Price", "Units"], ["a", 2.0, 10.0], ["b", 3.0, 4.0], ["c", 5.0, ""], ["d", 4.0, 5.0]]
    both = {"form": "agg", "aggregate": "sum", "answer_type": "number", "measure": [("Price", 0.4), ("Units", 0.4)]}
    product = 'the total of Price times Units on "Visits"'
    said, _listed, _transport = _all_listed("what is the total of price times units", sales, _counting_rule({**both, "row_formula": "a × b"}))
    assert said.listed_read_as[0] == product and said.listed_rows[0] == ((52.0,),), said.listed_read_as[:3]
    said, _listed, _transport = _all_listed("what are the totals of price and of units", sales, _counting_rule(both))
    worded = [line for line in said.listed_read_as[:2] if any(f" {word} " in line for word in ("times", "plus", "minus", "over"))]
    assert not worded and len(said.listed_read_as) > 2 and all(line.startswith("the total of ") for line in said.listed_read_as[:2]), said.listed_read_as[:6]


def test_the_kinds_call_reads_the_kinds_of_question_the_language_had_no_form_for() -> None:
    """The written sweep over DataBench's training tables (2026-12-23, 1,887 questions): "where does alabama rank among
    states by number of tornadoes" was answered 2,358 for 10, "how many song titles appear more than once" counted the
    lines of a number above 1, "which day of the week has the most trips" named one date, and "patients with
    hypertension or heart disease" was read as both at once; and the generated sweep of the same day: "how many names
    have more than 29 characters" counted one line. The kinds call asks the five of the question alone, in one body of
    its own beside the reading call (so no body recorded before it changes), the day of the week only of a workbook
    holding a column of days, and a sixth, a column against a figure of its own ("how many passengers have an age
    above the average" counted every line); a kind the API holds likelier than none joins the reading as its
    coordinate, and the decoder builds that kind's programs only there. A seventh and an eighth: one average over a
    column's groups ("the average number of patients per sex" was each sex's count) and a change as a share of where it
    started ("the percent change from 2020 to 2021" was the ratio of the two). An eleventh and a twelfth, each asked
    only of a workbook that holds its columns: a number column's percentile at a listed percent ("what is the 90th
    percentile of ladder score" was the column's average), of a workbook holding a column of numbers, and two number
    columns' correlation ("what is the correlation between pregnancies and glucose" was one column's average), of one
    holding a table of two. Negative: a kind no likelier than none adds nothing, and a question read as none of them
    lists what it listed before the call. A thirteenth, of a workbook holding a table of two number columns as the
    correlation is: whether the question multiplies two of them line by line ("what is the sum of age times resting bp
    across all patients" was the total of RestingBP) or asks one's average weighted by the other ("what is the average
    age weighted by resting bp" was the plain average)."""
    from engine.program.closed import (CHANGE_OPTIONS, EXTENT_OF, GROUPS_OF, KINDS, LENGTH_OF, OWN_OF, PAIRS_OF, PER_OF, PERCENTILE_OF, PERCENTILE_OPTIONS, RELATION_OPTIONS,
                                       kinds_record, kinds_scores)
    from engine.program.names import (AVG, CHANGE_SHARE, COUNT, EITHER_OR, EXTENT_DAYS, GRAIN_MONTH, GRAIN_WEEKDAY, GRAIN_YEAR, KEPT_OVERALL, KEPT_REPEATED, KEPT_SINGLE, LENGTH_CHARACTERS,
                                      LENGTH_WORDS, MAX, MEDIAN, MIN, PAIRS_COUNTED, PAIRS_EACH, PAIRS_RANKED, PERCENTILE_LEVELS, PLACE_HELD, RELATION_CORRELATION, SLOT_CHANGE,
                                      SLOT_EITHER, SLOT_EXTENT, SLOT_GRAIN, SLOT_GROUPS, SLOT_LENGTH, SLOT_OWN, SLOT_PAIRS, SLOT_PER, SLOT_PERCENTILE, SLOT_PLACE, SLOT_RELATION, SUM)
    state, questions = kinds_record("how many shops appear more than once", _catalog([["Name", "Amount"], ["a", 1.0], ["b", 2.0], ["c", 3.0]]))
    assert state == {"question": "how many shops appear more than once"}, "the question alone: no line of the workbook leaves with it"
    assert sorted(questions) == ["both_parts", "bound_deviations", "bound_multiple", "bound_within", "change_share", "column_pairs", "either_rows", "group_average", "group_gap", "kept_groups", "own_figure", "percentile_level", "place_held", "sheet_itself", "taken_numbers", "text_length"], \
        "no column of days: neither the day of the week nor what the days cover is asked; one column of numbers: a percentile is asked, and no correlation of two"
    assert all(NONE in asked["criteria"] and len(asked["criteria"]) >= 2 and asked["instructions"] for asked in questions.values())
    assert set(questions["kept_groups"]["criteria"]) == {*GROUPS_OF, NONE} and GROUPS_OF == {"g00": KEPT_REPEATED, "g01": KEPT_SINGLE, "g02": COUNT, "g03": SUM, "g04": AVG, "g05": KEPT_OVERALL}
    assert sorted(kinds_record("the busiest day of the week", _catalog(VISITS))[1]) == ["both_parts", "bound_deviations", "bound_multiple", "bound_within", "change_share", "column_pairs", "date_extent", "either_rows", "group_average", "group_gap", "kept_groups", "month_day", "own_figure", "percentile_level",
                                                                                         "place_held", "sheet_itself", "taken_numbers", "taken_rows", "text_length", "week_groups"]
    # a column of salaries reads as serial days; it is no date to ask a day of the week of
    salaries = kinds_record("the busiest day of the week", _catalog([["Name", "Salary"], ["a", 30000.0], ["b", 45000.0], ["c", 52000.0], ["d", 21000.0]]))[1]
    assert "week_groups" not in salaries and "date_extent" not in salaries
    assert [field for field, _slot, _read in KINDS] == ["kept_groups", "place_held", "week_groups", "either_rows", "text_length", "own_figure", "group_average", "change_share", "column_pairs",
                                                       "date_extent", "percentile_level", "column_relation", "taken_numbers", "column_product",
                                                       "hours_from", "hours_before", "hour_groups", "stands_with", "both_parts", "list_size",
                                                       "bound_multiple", "bound_deviations", "bound_within", "date_apart", "month_day", "group_gap", "taken_rows", "sheet_itself", "whole_order", "limit", "comes_to", "several", "time_groups", "listed"]
    assert not {"whole_order", "limit", "several", "time_groups"} & {*questions}, "asked in a call of their own (sorted_record)"
    # a percentile is asked of a workbook holding a column of numbers, at the listed whole percents (a quartile by the
    # percent it is), and a correlation of one holding a table of two; a workbook of text alone is asked neither
    unnumbered = kinds_record("the 90th percentile of the names", _catalog([["Name", "City"], ["a", "x"], ["b", "y"], ["c", "z"]]))[1]
    assert "percentile_level" not in unnumbered and "column_relation" not in unnumbered and "column_relation" not in questions
    paired = kinds_record("how correlated are age and score", _catalog(PEOPLE))[1]
    assert set(paired["column_relation"]["criteria"]) == {*RELATION_OPTIONS, NONE} == {"r00", NONE} and "percentile_level" in paired
    assert set(questions["percentile_level"]["criteria"]) == {*PERCENTILE_OF, NONE} and tuple(PERCENTILE_OF.values()) == PERCENTILE_LEVELS and PERCENTILE_OF["q05"] == 5 and PERCENTILE_OF["q90"] == 90
    assert PERCENTILE_OPTIONS["q90"] == "the 90th percentile" and PERCENTILE_OPTIONS["q01"] == "the 1st percentile" and PERCENTILE_OPTIONS["q25"] == "the 25th percentile: the first or lower quartile"
    assert PERCENTILE_OPTIONS["q75"] == "the 75th percentile: the third or upper quartile" and questions["percentile_level"]["criteria"]["q50"] == "the 50th percentile"
    assert set(questions["column_pairs"]["criteria"]) == {*PAIRS_OF, NONE} and PAIRS_OF == {"p00": PAIRS_COUNTED, "p01": PAIRS_RANKED, "p02": PAIRS_EACH}
    assert EXTENT_OF == {"x00": EXTENT_DAYS, "x01": GRAIN_YEAR, "x02": GRAIN_MONTH}
    assert set(questions["text_length"]["criteria"]) == {*LENGTH_OF, NONE} and set(questions["own_figure"]["criteria"]) == {*OWN_OF, NONE}
    assert set(questions["group_average"]["criteria"]) == {*PER_OF, NONE} and PER_OF == {"a00": COUNT, "a01": SUM} and set(questions["change_share"]["criteria"]) == {*CHANGE_OPTIONS, NONE}
    term = round(W * (math.log(0.9) - math.log(0.05)), 4)
    assert kinds_scores({}, {"own_figure": {"o00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_OWN, AVG): term}
    assert kinds_scores({}, {"kept_groups": {"g05": 0.9, NONE: 0.05}}) == {coordinate(SLOT_GROUPS, KEPT_OVERALL): term}, "the overall average"
    # a date column's latest or earliest year or month is its highest or lowest, read as the number's is: at the likelier of the two options
    assert OWN_OF == {"o00": AVG, "o01": MEDIAN, "o02": MAX, "o03": MIN, "o04": MAX, "o05": MIN}
    assert kinds_scores({}, {"own_figure": {"o04": 0.9, "o02": 0.02, NONE: 0.05}}) == {coordinate(SLOT_OWN, MAX): term} == kinds_scores({}, {"own_figure": {"o02": 0.9, NONE: 0.05}})
    assert kinds_scores({}, {"column_pairs": {"p00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_PAIRS, PAIRS_COUNTED): term} and kinds_scores({}, {"column_pairs": {"p02": 0.9, NONE: 0.05}}) == {coordinate(SLOT_PAIRS, PAIRS_EACH): term}
    assert kinds_scores({}, {"date_extent": {"x00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_EXTENT, EXTENT_DAYS): term} and kinds_scores({}, {"date_extent": {"x02": 0.9, NONE: 0.05}}) == {coordinate(SLOT_EXTENT, GRAIN_MONTH): term}
    assert kinds_scores({}, {"group_average": {"a00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_PER, COUNT): term} and kinds_scores({}, {"group_average": {"a01": 0.9, NONE: 0.05}}) == {coordinate(SLOT_PER, SUM): term}
    assert kinds_scores({}, {"percentile_level": {"q90": 0.9, NONE: 0.05}}) == {coordinate(SLOT_PERCENTILE, 90): term} == {"percentile:90": term}
    assert kinds_scores({}, {"percentile_level": {"q25": 0.5, "q75": 0.3, NONE: 0.1}}) == {coordinate(SLOT_PERCENTILE, 25): round(W * (math.log(0.5) - math.log(0.1)), 4),
                                                                                         coordinate(SLOT_PERCENTILE, 75): round(W * (math.log(0.3) - math.log(0.1)), 4)}
    assert kinds_scores({}, {"column_relation": {"r00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_RELATION, RELATION_CORRELATION): term} == {"relation:correlation": term}
    assert kinds_scores({}, {"percentile_level": {"q90": 0.05, NONE: 0.9}, "column_relation": {"r00": 0.05, NONE: 0.9}}) == {}
    from engine.program.closed import PRODUCT_OF, PRODUCT_OPTIONS, PRODUCT_QUESTION
    from engine.program.names import PRODUCT_LINES, PRODUCT_WEIGHTED, SLOT_PRODUCT
    assert set(paired["column_product"]["criteria"]) == {*PRODUCT_OPTIONS, NONE} == {"t00", "t01", NONE} and paired["column_product"]["instructions"] == PRODUCT_QUESTION
    assert PRODUCT_OF == {"t00": PRODUCT_LINES, "t01": PRODUCT_WEIGHTED} and "column_product" not in questions and "column_product" not in unnumbered
    assert kinds_scores({}, {"column_product": {"t00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_PRODUCT, PRODUCT_LINES): term} == {"product:lines": term}
    assert kinds_scores({}, {"column_product": {"t01": 0.9, NONE: 0.05}}) == {"product:weighted": term}
    assert kinds_scores({}, {"column_product": {"t00": 0.05, "t01": 0.05, NONE: 0.9}}) == {}
    # the days between two dates of a row ("what is the average number of days between recorded date and published
    # date" was 'the average of the cells in talk_id to duration', the generated sweep of 2026-12-23: none of 6 right):
    # asked of a workbook holding a table of two date columns alone, a figure of the days or the rows kept by them
    from engine.program.closed import APART_OF, APART_OPTIONS
    from engine.program.names import APART_FIGURE, APART_LINES, SLOT_APART
    tickets = [["Ticket", "Opened", "Closed"], ["a", "2024-01-01", "2024-01-11"], ["b", "2024-02-27", "2024-03-02"], ["c", "2024-05-05", "2024-05-06"]]
    dated = kinds_record("the average days from opened to closed", _catalog(tickets))[1]
    assert set(dated["date_apart"]["criteria"]) == {*APART_OPTIONS, NONE} == {"t00", "t01", NONE} and APART_OF == {"t00": APART_FIGURE, "t01": APART_LINES}
    assert "between two different dates of the same row" in dated["date_apart"]["instructions"] and "date_extent" in dated
    assert all("date_apart" not in asked for asked in (questions, salaries, unnumbered, kinds_record("the busiest day of the week", _catalog(VISITS))[1])), "one date column or none: not asked"
    assert kinds_scores({}, {"date_apart": {"t00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_APART, APART_FIGURE): term} == {"apart:figure": term}
    assert kinds_scores({}, {"date_apart": {"t01": 0.9, NONE: 0.05}}) == {coordinate(SLOT_APART, APART_LINES): term} == {"apart:lines": term}
    assert kinds_scores({}, {"date_apart": {"t00": 0.04, "t01": 0.05, NONE: 0.9}}) == {}
    # a day of any month ("how many talks have a recorded date on day 15 of any month" was 'the number of lines where
    # recorded_date holds "15"', the generated sweep of 2026-12-23): asked of a workbook holding a column of days, each
    # day 1 to 31 an option read as the period of that name, which only the kinds reading holds
    from engine.program.closed import MONTHDAY_OF, MONTHDAY_OPTIONS
    assert set(dated["month_day"]["criteria"]) == {*MONTHDAY_OPTIONS, NONE} and len(MONTHDAY_OPTIONS) == 31 and MONTHDAY_OF["n15"] == "d15" and MONTHDAY_OF["n01"] == "d01"
    assert MONTHDAY_OPTIONS["n01"] == "day 1 of a month: the 1st" and MONTHDAY_OPTIONS["n22"] == "day 22 of a month: the 22nd" and dated["month_day"]["criteria"][NONE] == "no day of the month"
    assert "one day of the month, whatever the month and the year" in dated["month_day"]["instructions"]
    assert all("month_day" not in asked for asked in (questions, salaries, unnumbered)), "no column of days, or serial days of salaries: not asked"
    assert kinds_scores({}, {"month_day": {"n15": 0.9, NONE: 0.05}}) == {coordinate(SLOT_PERIOD, "d15"): term} == {"period:d15": term}
    assert kinds_scores({}, {"month_day": {"n15": 0.04, NONE: 0.9}}) == {}
    assert kinds_scores({}, {"change_share": {"c00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_CHANGE, CHANGE_SHARE): term} and kinds_scores({}, {"change_share": {"c00": 0.05, NONE: 0.9}}) == {}
    assert kinds_scores({}, {"kept_groups": {"g00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_GROUPS, KEPT_REPEATED): term}
    assert kinds_scores({}, {"kept_groups": {"g03": 0.9, NONE: 0.05}}) == {coordinate(SLOT_GROUPS, SUM): term}
    assert kinds_scores({}, {"place_held": {"k00": 0.9, NONE: 0.05}, "week_groups": {"w00": 0.9, NONE: 0.05}, "either_rows": {"e00": 0.9, NONE: 0.05}}) == {
        coordinate(SLOT_PLACE, PLACE_HELD): term, coordinate(SLOT_GRAIN, GRAIN_WEEKDAY): term, coordinate(SLOT_EITHER, EITHER_OR): term}
    # a length's unit: the one the question names, or both where it names none, each at the likelier of its options
    assert kinds_scores({}, {"text_length": {"l00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_LENGTH, LENGTH_CHARACTERS): term}
    assert kinds_scores({}, {"text_length": {"l01": 0.9, NONE: 0.05}}) == {coordinate(SLOT_LENGTH, LENGTH_WORDS): term}
    assert kinds_scores({}, {"text_length": {"l02": 0.9, NONE: 0.05}}) == {coordinate(SLOT_LENGTH, LENGTH_CHARACTERS): term, coordinate(SLOT_LENGTH, LENGTH_WORDS): term}
    units = kinds_scores({}, {"text_length": {"l00": 0.5, "l02": 0.3, NONE: 0.1}})
    assert units[coordinate(SLOT_LENGTH, LENGTH_CHARACTERS)] == round(W * (math.log(0.5) - math.log(0.1)), 4) > units[coordinate(SLOT_LENGTH, LENGTH_WORDS)] == round(W * (math.log(0.3) - math.log(0.1)), 4)
    both = kinds_scores({}, {"kept_groups": {"g02": 0.5, "g03": 0.3, NONE: 0.1}})
    assert set(both) == {coordinate(SLOT_GROUPS, COUNT), coordinate(SLOT_GROUPS, SUM)} and both[coordinate(SLOT_GROUPS, COUNT)] > both[coordinate(SLOT_GROUPS, SUM)]
    # no kind likelier than none, an equal share, or no answer: the reading as it stood
    held = {"x": 1.0}
    for fields in ({"kept_groups": {"g00": 0.1, NONE: 0.8}, "place_held": {"k00": 0.2, NONE: 0.8}, "either_rows": {"e00": 0.3, NONE: 0.7}},
                   {"kept_groups": {**{option: 1 / 6 for option in GROUPS_OF}, NONE: 1 / 6}, "week_groups": {"w00": 0.5, NONE: 0.5}}, {}, {"kept_groups": {}}):
        assert kinds_scores(held, fields) == held, fields

    # through the whole path, each kind listed first with its answer where the call reads it, and not listed where it does not
    yes = lambda option: (lambda question: {option: 0.9, NONE: 0.05})     # noqa: E731
    the_set = lambda *values: (lambda question: {next(option for option, text in question["criteria"].items() if sorted(text.split(" and ")) == sorted(values)): 0.9})     # noqa: E731
    cases = (
        ("how many shops appear more than once", {"form": "agg", "aggregate": "countd", "answer_type": "count", "measure": "Shop"}, {"kept_groups": yes("g00")},
         'the number of different Shop on "Visits", each on more than one line', ((2,),)),      # Acme and Bolt
        ("which shops have a total spend above 8", {"form": "show", "answer_type": "list", "shown": "Shop", "filter": "Spend", "comparison": ">"}, {"kept_groups": yes("g03"), **_compared({"8": OVER})},
         'the different Shop on "Visits", each with a total of Spend above 8', (("Acme",), ("Crux",))),      # 13 and 9; Bolt 6, Dune 4
        ("where does Bolt rank among the shops by total spend",
         {"form": "rank", "entity": "group", "direction": "highest", "aggregate": "sum", "key": "Shop", "measure": "Spend", "filter": "Shop", "value": "'Bolt'", "answer_type": "number"},
         {"place_held": yes("k00"), "value_set": the_set("Shop = 'Bolt'")}, 'the rank of "Bolt" among the 4 different Shop on "Visits" by total of Spend, the highest first', ((3,),)),
        ("which day of the week has the most visits", {"form": "rank", "entity": "group", "direction": "highest", "aggregate": "count", "key": "Day", "answer_type": "name"},
         {"week_groups": yes("w00")}, 'the day of the week of Day with the most lines on "Visits"', (("Monday", 3),)),      # January 5, 12 and 19 of 2026
        ("how many visits were by a member or on a trial",
         {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": [("Member", 0.4), ("Trial", 0.4)], "value": [("Member = 'yes'", 0.4), ("Trial = 'yes'", 0.4)]},
         {"either_rows": yes("e00"), "value_set": the_set("Member = 'yes'", "Trial = 'yes'"), "value_count": lambda question: {_option(question, "2"): 0.9}},
         'the number of lines on "Visits" where either Member is "yes" or Trial is "yes"', ((3,),)),      # Austin, Mobile, Selma
        # a text by its length: "which name is the longest" named the name on the most lines, and "how many names have
        # more than 29 characters" counted one line (the generated sweep, 2026-12-23: no length question right)
        ("which city has the shortest name", {"form": "rank", "entity": "line", "direction": "lowest", "shown": "City", "answer_type": "name"}, {"text_length": yes("l02")},
         'City of the line with the lowest number of characters of City on "Visits"', (("Waco", 4.0),)),
        ("how many cities have a name longer than 5 characters", {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "City", "comparison": ">"}, {"text_length": yes("l00"), **_compared({"5": OVER})},
         'the number of lines on "Visits" where the number of characters of City is above 5', ((4,),)),      # Austin, Dallas, Mobile, Topeka
        # a column against its own figure: "how many passengers have an age above the average" counted every line,
        # and "how many have the highest age" printed the lines of each age (the generated sweep, 2026-12-23)
        ("how many visits spent more than the average", {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Spend", "comparison": ">"}, {"own_figure": yes("o00")},
         'the number of lines on "Visits" where Spend is above the average of Spend', ((3,),)),      # 5, 7 and 9 above 32/7
        ("how many visits had the lowest spend", {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Spend"}, {"own_figure": yes("o03")},
         'the number of lines on "Visits" where Spend is equal to the lowest of Spend', ((1,),)),      # Waco's 1
        # one average over a column's groups: "what is the average number of patients per sex" was answered with each
        # sex's count (the generated sweep, 2026-12-23: none of 10 right); read as a figure for each group, as the
        # reading call reads it, the kind's own program still stands first
        ("what is the average number of visits per shop", {"form": "breakdown", "aggregate": "count", "answer_type": "number", "key": "Shop"}, {"group_average": yes("a00")},
         'the average number of lines per different Shop on "Visits"', ((1.75,),)),      # seven visits to four shops
        ("what is the average total spend per shop", {"form": "breakdown", "aggregate": "sum", "measure": "Spend", "answer_type": "number", "key": "Shop"}, {"group_average": yes("a01")},
         'the average total of Spend per different Shop on "Visits"', ((8.0,),)),      # 32 over four shops
    )
    for question, wanted, kind, line, rows in cases:
        said, listed, transport = _all_listed(question, VISITS, _counting_rule(wanted, kind))
        assert listed.get(line) == rows, (question, line, listed)
        # the hermetic backbone reads every question's answer as a number, so a count stands before any yes or no: a yes
        # or no is held to be the first of those listed
        ranked = [found for found in _late_lines(said) if found.startswith("whether ")] if wanted["form"] == "check" else _late_lines(said)
        assert ranked[0] == line, (question, _late_lines(said)[:3])
        kinds_bodies = [body for body in transport.bodies if "kept_groups" in body["questions"]]
        assert len(kinds_bodies) == 1 and sorted(kinds_bodies[0]["questions"]) == ["both_parts", "bound_deviations", "bound_multiple", "bound_within", "change_share", "column_pairs", "date_extent", "either_rows", "group_average", "group_gap", "kept_groups", "month_day", "own_figure", "percentile_level",
                                                                                   "place_held", "sheet_itself", "taken_numbers", "taken_rows", "text_length", "week_groups"], question
        assert json.loads(kinds_bodies[0]["input"][len("STATE:\n"):]) == {"question": question}
        plain, unread, plain_transport = _all_listed(question, VISITS, _counting_rule(wanted, {name: answered for name, answered in kind.items() if name.startswith(("value", "compared"))}))
        assert line not in unread, (question, "listed though the kinds call read none")
        # three lists: a kind's forms stand on the kinds list alone. The stock choice and the late one, where the late
        # list is another list, are asked the bodies they are asked with the kind read as none, whatever the kinds
        # call reads
        earlier = [sent for sent, offered in _choice_bodies(transport) if not any(line in text for text in offered)]
        assert said.kinds_asked and len(_choice_bodies(transport)) == 2 + said.late_asked and len(earlier) == 1 + said.late_asked, (question, len(_choice_bodies(transport)))
        assert sorted(earlier) == sorted(sent for sent, _offered in _choice_bodies(plain_transport)), (question, "the stock list or the late list moved with the kinds call")
        assert not plain.kinds_asked and line not in said.late_read_as and line not in (_served_list(said) if not said.kinds else ()), (question, "a kind's form on an earlier list")
        kept_by_own = lambda found: " where " in found and any(figure in found.split(" where ", 1)[1] for figure in ("the average of Spend", "the lowest of Spend"))     # noqa: E731
        assert not any(" each on " in found or " each with " in found or found.startswith("the rank of ") or "day of the week of" in found or "where either " in found
                       or "number of characters of" in found or kept_by_own(found) or (found.startswith("whether ") and " is on " in found)
                       or " per different " in found or found.endswith("as a share of the first") for found in unread), (question, [found for found in unread])
    # a yes or no of the kept groups: "does any city appear more than once" was answered "True", whether the number of
    # different cities is above 1 (the generated sweep, 2026-12-23: four of four wrong, two with no warning). Since
    # 2026-12-24 it stands on every list, beside the check of whether every value is its own (S2, decoder.check_frames):
    # listed with its answer where the kinds call reads groups so kept, and where it reads none, no kinds list asked
    for question, wanted, line, rows in (
            ("does any shop appear more than once", {"form": "check", "quantifier": "any", "aggregate": "countd", "answer_type": "yes_no", "measure": "Shop"},
             'whether any Shop on "Visits" is on more than one line', (("True",),)),      # Acme and Bolt
            ("does any city appear more than once", {"form": "check", "quantifier": "any", "aggregate": "countd", "answer_type": "yes_no", "measure": "City"},
             'whether any City on "Visits" is on more than one line', (("False",),))):    # each city is on one line
        _said, listed, _transport = _all_listed(question, VISITS, _counting_rule(wanted, {"kept_groups": yes("g00")}))
        plain, unread, _plain_transport = _all_listed(question, VISITS, _counting_rule(wanted, {}))
        assert listed.get(line) == rows and unread.get(line) == rows and not plain.kinds_asked, (question, sorted(unread)[:4])
    # the pairs two columns make, what a date column's days cover and the rows of its latest month (the generated
    # sweep, 2026-12-23: none of 34 pair questions right, 1 of 6 spans, none of 4 counts of years, 1 of 4 of the last
    # year): each listed with its answer among the kinds list's first two where the call reads it, on no earlier list,
    # and nowhere where it reads none. A number column's percentile and two number columns' correlation the same (34
    # of 35 percentile questions were answered with the column's average, and none of 31 correlations was right), the
    # correlation on a sheet of two columns of numbers (a case's own sheet is its last part; the helper names it
    # "Visits" as it names every sheet)
    plots = [["Plot", "Rain", "Yield"], ["a", 1.0, 1.0], ["b", 2.0, 3.0], ["c", 3.0, 2.0], ["d", 4.0, 4.0]]
    sales = [["Item", "Price", "Units"], ["a", 2.0, 10.0], ["b", 3.0, 4.0], ["c", 5.0, ""], ["d", 4.0, 5.0]]
    more = (
        ("how many different combinations of shop and member are there", {"form": "agg", "aggregate": "countd", "answer_type": "count", "measure": [("Shop", 0.4), ("Member", 0.4)]},
         {"column_pairs": yes("p00")}, 'the number of different pairs of Shop and Member on "Visits"', ((6,),)),      # Acme with no twice
        ("which combination of shop and member has the most visits", {"form": "rank", "entity": "group", "direction": "highest", "aggregate": "count", "key": [("Shop", 0.4), ("Member", 0.4)], "answer_type": "name"},
         {"column_pairs": yes("p01")}, 'the pair of Shop and Member with the most lines on "Visits"', (("Acme", "no", 2),)),
        ("the number of visits for each shop and member", {"form": "breakdown", "aggregate": "count", "answer_type": "count", "key": [("Shop", 0.4), ("Member", 0.4)]},
         {"column_pairs": yes("p02")}, 'the number of lines for each Shop and Member on "Visits"',
         (("Acme", "yes", 1), ("Acme", "no", 2), ("Bolt", "no", 1), ("Crux", "no", 1), ("Bolt", "yes", 1), ("Dune", "no", 1))),
        ("how many days passed between the first and the last visit", {"form": "calc", "calc_op": "difference", "aggregate": [("highest", 0.4), ("lowest", 0.4)], "measure": "Day", "answer_type": "number"},
         {"date_extent": yes("x00")}, 'the number of days from the earliest of Day on "Visits" to the latest of Day on "Visits"', ((14.0,),)),      # January 5 to 19
        ("in how many separate months were there visits", {"form": "agg", "aggregate": "countd", "answer_type": "count", "measure": "Day"},
         {"date_extent": yes("x02")}, 'the number of different months of Day on "Visits"', ((1,),)),
        ("how many visits were in the latest month of the data", {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Day"},
         {"own_figure": yes("o04")}, 'the number of lines on "Visits" where Day is in the latest month of Day', ((7,),)),
        # Spend's numbers are 1 2 4 4 5 7 9: the 90th percentile stands at position 0.9 x 6 = 5.4, the 7 and 0.4 of the
        # step to 9; the first quartile at position 1.5, halfway from the 2 to the 4
        ("what is the 90th percentile of spend", {"form": "agg", "answer_type": "number", "measure": "Spend"},
         {"percentile_level": yes("q90")}, 'the 90th percentile of Spend on "Visits"', ((7.8,),)),
        ("what is the first quartile of spend", {"form": "agg", "answer_type": "number", "measure": "Spend"},
         {"percentile_level": yes("q25")}, 'the 25th percentile of Spend on "Visits"', ((3.0,),)),
        # (1, 1) (2, 3) (3, 2) (4, 4): 4 x 29 - 10 x 10 = 16 over the root of the two spreads, 20 and 20
        ("what is the correlation between rain and yield", {"form": "agg", "answer_type": "number", "measure": [("Rain", 0.4), ("Yield", 0.4)]},
         {"column_relation": yes("r00")}, 'the correlation of Rain and Yield on "Visits"', ((0.8,),), plots),
        # two number columns multiplied line by line, and one's average weighted by the other, the reading naming one of
        # the two as the measure, as it named RestingBP alone for "what is the sum of age times resting bp across all
        # patients" (the generated sweep, 2026-12-23: none of 7 right): 2 x 10 + 3 x 4 + 4 x 5 = 52, the line with no
        # units in neither total, over 10 + 4 + 5 units
        # the reading call's formula answer reads a × b, as the API reads it (0.997 for "the total of unit price times
        # quantity", 2026-12-24): the two columns' product under the formula a person would pick
        ("what is the total of price times units", {"form": "agg", "aggregate": "sum", "answer_type": "number", "measure": "Units", "row_formula": "a × b"},
         {"column_product": yes("t00")}, 'the total of Price times Units on "Visits"', ((52.0,),), sales),
        ("what is the average price weighted by units", {"form": "agg", "aggregate": "avg", "answer_type": "number", "measure": "Price"},
         {"column_product": yes("t01")}, 'the average of Price weighted by Units on "Visits"', ((float(f"{52 / 19:.15g}"),),), sales),
    )
    for question, wanted, kind, line, rows, *sheet in more:
        sheet = sheet[0] if sheet else VISITS
        said, listed, transport = _all_listed(question, sheet, _counting_rule(wanted, kind))
        assert said.kinds_asked and listed.get(line) == rows and line in _late_lines(said)[:2], (question, _late_lines(said)[:3])
        assert line not in said.late_read_as and (said.kinds or line not in _served_list(said)), (question, "a kind's form on an earlier list")
        plain, unread, plain_transport = _all_listed(question, sheet, _counting_rule(wanted))
        assert line not in unread and not plain.kinds_asked, (question, "listed though the kinds call read none")
        earlier = [sent for sent, offered in _choice_bodies(transport) if not any(line in text for text in offered)]
        assert sorted(earlier) == sorted(sent for sent, _offered in _choice_bodies(plain_transport)), (question, "the stock list or the late list moved with the kinds call")
    # the days between two date columns of a row: "what is the average number of days between recorded date and
    # published date" and "how many talks took more than 104 days from recorded date to published date" were answered
    # with an average of unrelated columns and the count of every line (the generated sweep, 2026-12-23: none of 6 right).
    # Days: a 10, b 4 (the leap day inside), c none (no closing day), e 0, g 40 (across the new year).
    tickets = [["Ticket", "Opened", "Closed", "Team"], ["a", "2024-01-01", "2024-01-11", "east"], ["b", "2024-02-27", "2024-03-02", "west"], ["c", "2024-05-05", "", "east"],
               ["e", "2024-07-10", "2024-07-10", "east"], ["g", "2023-12-25", "2024-02-03", "west"]]
    apart = (
        ("what is the average number of days from opened to closed", {"form": "agg", "aggregate": "average", "answer_type": "number", "measure": [("Opened", 0.4), ("Closed", 0.4)]},
         {"date_apart": yes("t00")}, 'the average of the days from Opened to Closed on "Visits"', ((13.5,),)),
        ("how many tickets took more than 5 days from opened to closed", {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": [("Opened", 0.4), ("Closed", 0.4)], "comparison": ">"},
         {"date_apart": yes("t01")}, 'the number of lines on "Visits" where Closed is more than 5 days after Opened', ((2,),)),
    )
    for question, wanted, kind, line, rows in apart:
        said, listed, transport = _all_listed(question, tickets, _counting_rule(wanted, kind))
        assert said.kinds_asked and listed.get(line) == rows and line in _late_lines(said)[:2], (question, listed.get(line), _late_lines(said)[:3])
        assert line not in said.late_read_as and (said.kinds or line not in _served_list(said)), (question, "a kind's form on an earlier list")
        kinds_bodies = [body for body in transport.bodies if "kept_groups" in body["questions"]]
        assert len(kinds_bodies) == 1 and "date_apart" in kinds_bodies[0]["questions"], question
        plain, unread, plain_transport = _all_listed(question, tickets, _counting_rule(wanted))
        assert line not in unread and not plain.kinds_asked and not any(" days after " in found or "the days from " in found for found in unread), (question, "listed though the kinds call read none")
        earlier = [sent for sent, offered in _choice_bodies(transport) if not any(line in text for text in offered)]
        assert sorted(earlier) == sorted(sent for sent, _offered in _choice_bodies(plain_transport)), (question, "the stock list or the late list moved with the kinds call")
    # a day of any month: "how many talks have a recorded date on day 15 of any month" was 'the number of lines where
    # recorded_date holds "15"' (Ted: 525, where 229 fall on a 15th; the generated sweep, 2026-12-23). On a 15th: a, c
    # (at a time of day) and e; d has no date. The kinds call's day reaches the kinds reading alone: the stock list and
    # the late list ask what they asked without it.
    talks = [["Talk", "Recorded", "Views"], ["a", "2015-03-15", 1.0], ["b", "2015-04-02", 2.0], ["c", "2016-01-15 10:00:00", 3.0], ["d", "", 4.0],
             ["e", "2020-02-15", 5.0], ["f", "2015-12-01", 6.0]]
    question = "how many talks have a recorded date on day 15 of any month"
    wanted = {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": [("Recorded", 0.8)]}
    line = 'the number of lines on "Visits" where Recorded falls on day 15 of a month'
    said, listed, transport = _all_listed(question, talks, _counting_rule(wanted, {"month_day": yes("n15")}))
    assert said.kinds_asked and listed.get(line) == ((3,),) and line in _late_lines(said)[:2], (listed.get(line), _late_lines(said)[:3])
    assert line not in said.late_read_as and (said.kinds or line not in said.listed_read_as), "a kind's form on an earlier list"
    kinds_bodies = [body for body in transport.bodies if "kept_groups" in body["questions"]]
    assert len(kinds_bodies) == 1 and "month_day" in kinds_bodies[0]["questions"] and "date_apart" not in kinds_bodies[0]["questions"], "one date column: the day asked, the days between two not"
    plain, unread, plain_transport = _all_listed(question, talks, _counting_rule(wanted))
    assert line not in unread and not plain.kinds_asked and not any("day 15 of a month" in found for found in unread), "listed though the kinds call read none"
    earlier = [sent for sent, offered in _choice_bodies(transport) if not any(line in text for text in offered)]
    assert sorted(earlier) == sorted(sent for sent, _offered in _choice_bodies(plain_transport)), "the stock list or the late list moved with the kinds call"
    # a change as a share of where it started: "the percent change in reviews from 2020 to 2021" was answered with the
    # ratio of the two counts (the generated sweep, 2026-12-23: none of 4 right). Both ways round are listed, the
    # choice deciding which the question starts from, before the ratio; with the kind read as none, no change is listed
    question, wanted = "by what percent does spend change from non-members to members", {
        "form": "calc", "calc_op": "ratio", "aggregate": "sum", "measure": "Spend", "answer_type": "percent", "filter": "Member", "value": [("Member = 'yes'", 0.4), ("Member = 'no'", 0.4)]}
    values = {"value_set": the_set("Member = 'no'", "Member = 'yes'"), "value_count": lambda asked: {_option(asked, "2"): 0.9}}
    said, listed, _ = _all_listed(question, VISITS, _counting_rule(wanted, {"change_share": yes("c00"), **values}))
    fell = 'the change from the total of Spend on "Visits" where Member is "no" to the total of Spend on "Visits" where Member is "yes", as a share of the first'
    rose = 'the change from the total of Spend on "Visits" where Member is "yes" to the total of Spend on "Visits" where Member is "no", as a share of the first'
    assert listed.get(fell) == ((-0.72,),) and listed.get(rose) == ((2.57142857142857,),), listed      # 25 without against 7 with, as shown: 15 digits
    assert set(_late_lines(said)[:2]) == {fell, rose}, _late_lines(said)[:3]
    ratio = 'the total of Spend on "Visits" where Member is "no", over the total of Spend on "Visits" where Member is "yes"'
    assert listed.get(ratio) == ((3.57142857142857,),), "the ratio the reading call reads stays listed"
    _said, unread, _ = _all_listed(question, VISITS, _counting_rule(wanted, values))
    assert ratio in unread and not any(found.endswith("as a share of the first") for found in unread), [found for found in unread if found.endswith("first")]
    # the either's two sides read together are listed beside it, as before: the choice decides between them
    said, listed, _ = _all_listed(cases[4][0], VISITS, _counting_rule(cases[4][1], cases[4][2]))
    assert listed.get('the number of lines on "Visits" where Member is "yes" and Trial is "yes"') == ((1,),), listed      # Selma alone


def test_the_kinds_call_reads_a_question_of_the_sheet_itself() -> None:
    """"How many columns does the sheet have" and "how many columns are there in the sheet" were answered with the
    number of lines (Heart's 12 columns read 918, Titanic's 8 read 887), and "which column has the most missing
    values" or "which column has the most blank cells" with the column of the highest total or of the most of some text
    (the generated sweep over DataBench's training tables, 2026-12-23: none of 47 right, and 3 of 29). The kinds call
    asks every workbook whether the question asks about the sheet itself (sheet_itself): how many columns it has, read
    as sheet:columns, or which of its columns holds the most blank or missing cells, read as sheet:blanks. Through the
    whole path the kind's program is listed with its answer among the kinds list's first two, on no earlier list, and
    not at all where the call reads none; the stock list and the late list are asked what they were asked. Negative:
    an option no likelier than none adds nothing."""
    from engine.program.closed import SHEET_OF, SHEET_OPTIONS, SHEET_QUESTION, kinds_record, kinds_scores
    from engine.program.names import SHEET_BLANKS, SHEET_COLUMNS, SLOT_SHEET
    for rows in ([["Name", "City"], ["a", "x"], ["b", "y"], ["c", "z"]], [["Name", "Amount"], ["a", 1.0], ["b", 2.0], ["c", 3.0]], VISITS):
        asked = kinds_record("how many columns does the sheet have", _catalog(rows))[1]["sheet_itself"]
        assert asked == {"instructions": SHEET_QUESTION, "criteria": {**SHEET_OPTIONS, NONE: "no question about the sheet's own columns"}}, "asked of every workbook"
    assert SHEET_OF == {"s00": SHEET_COLUMNS, "s01": SHEET_BLANKS} and set(SHEET_OPTIONS) == set(SHEET_OF)
    assert all(word in SHEET_QUESTION for word in ("how many columns", "blank", "missing", "none if it counts rows"))
    term = round(W * (math.log(0.9) - math.log(0.05)), 4)
    assert kinds_scores({}, {"sheet_itself": {"s00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_SHEET, SHEET_COLUMNS): term} == {"sheet:columns": term}
    assert kinds_scores({}, {"sheet_itself": {"s01": 0.9, NONE: 0.05}}) == {coordinate(SLOT_SHEET, SHEET_BLANKS): term} == {"sheet:blanks": term}
    assert kinds_scores({}, {"sheet_itself": {"s00": 0.05, "s01": 0.04, NONE: 0.9}}) == {}
    # Visits has six columns; of the crew's four, Age is blank on three lines (Bo's, Cy's and Ed's), Port on two, Fare on one
    crew = [["Name", "Port", "Age", "Fare"], ["Ann", "Cork", 22.0, 7.25], ["Bo", "", None, 8.05], ["Cy", "Leeds", None, None], ["Di", "", 30.0, 9.5], ["Ed", "York", None, 6.0]]
    yes = lambda option: (lambda question: {option: 0.9, NONE: 0.05})     # noqa: E731
    cases = (("how many columns does the sheet have", {"form": "agg", "aggregate": "count", "answer_type": "count"}, "s00", 'the number of columns of "Visits"', ((6,),), VISITS),
             ("which column has the most missing values", {"form": "rank", "direction": "highest", "answer_type": "name"}, "s01",
              'which of the columns of "Visits" holds the most blank cells', (("Age", 3),), crew))
    for question, wanted, option, line, rows, sheet in cases:
        said, listed, transport = _all_listed(question, sheet, _counting_rule(wanted, {"sheet_itself": yes(option)}))
        assert said.kinds_asked and listed.get(line) == rows and line in _late_lines(said)[:2], (question, _late_lines(said)[:3], listed.get(line))
        assert line not in said.late_read_as and (said.kinds or line not in _served_list(said)), (question, "a kind's form on an earlier list")
        kinds_bodies = [body for body in transport.bodies if "sheet_itself" in body["questions"]]
        assert len(kinds_bodies) == 1 and "kept_groups" in kinds_bodies[0]["questions"], (question, "one kinds call, its questions together")
        plain, unread, plain_transport = _all_listed(question, sheet, _counting_rule(wanted))
        assert line not in unread and not plain.kinds_asked, (question, "listed though the kinds call read none")
        earlier = [sent for sent, offered in _choice_bodies(transport) if not any(line in text for text in offered)]
        assert sorted(earlier) == sorted(sent for sent, _offered in _choice_bodies(plain_transport)), (question, "the stock list or the late list moved with the kinds call")


def test_the_kinds_call_reads_a_figure_of_the_few_highest_or_lowest_numbers() -> None:
    """"What is the total of the three highest age values" (Heart: 77 + 77 + 76) and "what do the 3 highest age values
    add up to" (Titanic: 80 + 74 + 71) were answered with a list of the three lines, and "what is the average of the
    five highest age values" with the average of the ages above 5 (the generated sweep over DataBench's training
    tables, 2026-12-23: none of 10 right, each marked very likely wrong). The kinds call asks a workbook holding a
    column of numbers whether the question asks one figure of the few highest or the few lowest numbers of a column
    (taken_numbers): an option for each end, read as taken:highest or taken:lowest; how many is the number the question
    states, and the figure the aggregate the reading call reads. Through the whole path the kind's program is listed
    with its answer among the kinds list's first two, on no earlier list, and not at all where the call reads none.
    Negative: a workbook of text alone is not asked, and an end no likelier than none adds nothing."""
    from engine.program.closed import TAKEN_OF, TAKEN_OPTIONS, kinds_record, kinds_scores
    from engine.program.names import HIGHEST, LOWEST, SLOT_TAKEN
    asked = kinds_record("what is the total of the three highest spend values", _catalog(VISITS))[1]["taken_numbers"]
    assert set(asked["criteria"]) == {*TAKEN_OF, NONE} == {"n00", "n01", NONE} and TAKEN_OF == {"n00": HIGHEST, "n01": LOWEST}
    assert asked["instructions"] and all(asked["criteria"][option] == TAKEN_OPTIONS[option] for option in TAKEN_OF) and asked["criteria"][NONE]
    assert "taken_numbers" not in kinds_record("the three highest names", _catalog([["Name", "City"], ["a", "x"], ["b", "y"], ["c", "z"]]))[1], "a workbook of text alone is not asked"
    term = round(W * (math.log(0.9) - math.log(0.05)), 4)
    assert kinds_scores({}, {"taken_numbers": {"n00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_TAKEN, HIGHEST): term} == {"taken:highest": term}
    assert kinds_scores({}, {"taken_numbers": {"n01": 0.9, NONE: 0.05}}) == {coordinate(SLOT_TAKEN, LOWEST): term} == {"taken:lowest": term}
    assert kinds_scores({}, {"taken_numbers": {"n00": 0.05, "n01": 0.05, NONE: 0.9}}) == {}
    # Spend holds 5 7 4 9 2 1 4: the three highest are 9 7 5, the three lowest 1 2 and the first 4 as listed (Bolt's at
    # Mobile; the other 4 is Dune's), and the average of the two highest is 8
    yes = lambda option: (lambda question: {option: 0.9, NONE: 0.05})     # noqa: E731
    cases = (("what is the total of the 3 highest spend values", "sum", "3", "n00", 'the total of the 3 highest Spend on "Visits"', ((21.0,),)),
             ("what do the 3 lowest spend values add up to", "sum", "3", "n01", 'the total of the 3 lowest Spend on "Visits"', ((7.0,),)),
             ("what is the average of the 2 highest spend values", "avg", "2", "n00", 'the average of the 2 highest Spend on "Visits"', ((8.0,),)))
    for question, figure, count, end, line, rows in cases:
        wanted = {"form": "agg", "aggregate": figure, "answer_type": "number", "measure": "Spend", "stated_number": count}
        said, listed, transport = _all_listed(question, VISITS, _counting_rule(wanted, {"taken_numbers": yes(end)}))
        assert said.kinds_asked and listed.get(line) == rows and line in _late_lines(said)[:2], (question, _late_lines(said)[:3], listed.get(line))
        assert line not in said.late_read_as and (said.kinds or line not in _served_list(said)), (question, "a kind's form on an earlier list")
        kinds_bodies = [body for body in transport.bodies if "taken_numbers" in body["questions"]]
        assert len(kinds_bodies) == 1 and "kept_groups" in kinds_bodies[0]["questions"], (question, "one kinds call, its questions together")
        plain, unread, plain_transport = _all_listed(question, VISITS, _counting_rule(wanted))
        assert line not in unread and not plain.kinds_asked, (question, "listed though the kinds call read none")


def test_the_kinds_call_reads_the_highest_groups_figure_against_the_lowests() -> None:
    """"What is the difference between the highest and the lowest average unit price across branch values" (Supermarket:
    1.828171) was answered 89.88, the column's own highest less its lowest, and "how far apart are the highest and lowest
    average tmin among the season values" (Climate: 14.38727) with each season's average (the generated sweep over
    DataBench's training tables, 2026-12-23: none of 13 right, each marked very likely wrong). The kinds call asks every
    workbook, a count of each group's rows needing no column of numbers, whether the question sets the highest group's
    figure against the lowest's (group_gap): an option for their difference and one for how many times one is the other,
    read as gap:difference or gap:ratio; each group's figure is the aggregate the reading call reads, the groups the key
    it reads. Through the whole path the kind's program is listed with its answer among the kinds list's first two, on
    no earlier list, and not at all where the call reads none; the stock list and the late list ask what they asked
    without it. Negative: an option no likelier than none adds nothing."""
    from engine.program.closed import GAP_OF, GAP_OPTIONS, kinds_record, kinds_scores
    from engine.program.names import GAP_DIFFERENCE, GAP_RATIO, SLOT_GAP
    asked = kinds_record("what is the gap between the highest and the lowest total spend of the shops", _catalog(VISITS))[1]["group_gap"]
    assert set(asked["criteria"]) == {*GAP_OF, NONE} == {"d00", "d01", NONE} and GAP_OF == {"d00": GAP_DIFFERENCE, "d01": GAP_RATIO}
    assert asked["instructions"] and all(asked["criteria"][option] == GAP_OPTIONS[option] for option in GAP_OF) and asked["criteria"][NONE]
    assert "group_gap" in kinds_record("how many more rows has the busiest city than the quietest", _catalog([["Name", "City"], ["a", "x"], ["b", "y"], ["c", "x"]]))[1], \
        "a workbook of text alone is asked: a count of each group's rows reads no number"
    term = round(W * (math.log(0.9) - math.log(0.05)), 4)
    assert kinds_scores({}, {"group_gap": {"d00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_GAP, GAP_DIFFERENCE): term} == {"gap:difference": term}
    assert kinds_scores({}, {"group_gap": {"d01": 0.9, NONE: 0.05}}) == {coordinate(SLOT_GAP, GAP_RATIO): term} == {"gap:ratio": term}
    assert kinds_scores({}, {"group_gap": {"d00": 0.05, "d01": 0.05, NONE: 0.9}}) == {}
    # Spend by Shop: Acme's 5, 7 and 1, Bolt's 4 and 2, Crux's 9, Dune's 4: totals 13, 6, 9 and 4, averages 13/3, 3, 9
    # and 4, lines 3, 2, 1 and 1
    yes = lambda option: (lambda question: {option: 0.9, NONE: 0.05})     # noqa: E731
    cases = (("what is the difference between the highest and the lowest total spend across the shops", {"aggregate": "sum", "calc_op": "difference", "measure": "Spend"}, "d00",
              'the highest total of Spend for each Shop on "Visits", minus the lowest', ((9.0,),)),
             ("how far apart are the highest and the lowest average spend among the shops", {"aggregate": "avg", "calc_op": "difference", "measure": "Spend"}, "d00",
              'the highest average of Spend for each Shop on "Visits", minus the lowest', ((6.0,),)),
             ("how many times the lowest total spend of a shop is the highest", {"aggregate": "sum", "calc_op": "/", "measure": "Spend"}, "d01",
              'the highest total of Spend for each Shop on "Visits", over the lowest', ((3.25,),)),
             ("how many more visits had the busiest shop than the quietest", {"aggregate": "count", "calc_op": "difference"}, "d00",
              'the highest number of lines for each Shop on "Visits", minus the lowest', ((2,),)))
    for question, read, option, line, rows in cases:
        wanted = {"form": "calc", "answer_type": "number", "key": "Shop", **read}
        said, listed, transport = _all_listed(question, VISITS, _counting_rule(wanted, {"group_gap": yes(option)}))
        assert said.kinds_asked and listed.get(line) == rows and line in _late_lines(said)[:2], (question, _late_lines(said)[:3], listed.get(line))
        assert line not in said.late_read_as and (said.kinds or line not in _served_list(said)), (question, "a kind's form on an earlier list")
        kinds_bodies = [body for body in transport.bodies if "group_gap" in body["questions"]]
        assert len(kinds_bodies) == 1 and "kept_groups" in kinds_bodies[0]["questions"], (question, "one kinds call, its questions together")
        plain, unread, plain_transport = _all_listed(question, VISITS, _counting_rule(wanted))
        assert line not in unread and not plain.kinds_asked, (question, "listed though the kinds call read none")
        earlier = [sent for sent, offered in _choice_bodies(transport) if not any(line in text for text in offered)]
        assert sorted(earlier) == sorted(sent for sent, _offered in _choice_bodies(plain_transport)), (question, "the stock list or the late list moved with the kinds call")


def test_the_kinds_call_reads_a_figure_of_the_few_rows_another_column_picks() -> None:
    """"What is the average tmin of the 10 days with the latest fecha" (Climate: 2.17) was answered with the average of
    tmin where fecha holds "10", and "what is the average views of the 10 talks with the latest recorded date" (Ted:
    381,216.0) with the average of views (the generated sweep over DataBench's training tables, 2026-12-23: none of 10
    right, each marked very likely wrong). The kinds call asks a workbook holding a table of a column of numbers beside
    another of numbers or of days whether the question asks one figure of a column over the few rows holding another
    column's highest or lowest values (taken_rows): an option for each end, read as taken_by:highest or
    taken_by:lowest; how many is the number the question states, the figure the aggregate the reading call reads.
    Through the whole path the kind's program is listed with its answer among the kinds list's first two, on no earlier
    list, and not at all where the call reads none. Negative: a workbook of one column of numbers and text, or of text
    alone, is not asked, and an end no likelier than none adds nothing."""
    from engine.program.closed import TAKEN_ROWS_OF, TAKEN_ROWS_OPTIONS, kinds_record, kinds_scores
    from engine.program.names import HIGHEST, LOWEST, SLOT_TAKEN_BY
    asked = kinds_record("what is the average spend of the 2 most recent visits", _catalog(VISITS))[1]["taken_rows"]
    assert set(asked["criteria"]) == {*TAKEN_ROWS_OF, NONE} == {"t00", "t01", NONE} and TAKEN_ROWS_OF == {"t00": HIGHEST, "t01": LOWEST}
    assert asked["instructions"] and all(asked["criteria"][option] == TAKEN_ROWS_OPTIONS[option] for option in TAKEN_ROWS_OF) and asked["criteria"][NONE]
    assert "taken_rows" not in kinds_record("the average amount of the 2 latest", _catalog([["Name", "Amount"], ["a", 1.0], ["b", 2.0], ["c", 3.0]]))[1], "one column of numbers orders no other"
    assert "taken_rows" not in kinds_record("the three highest names", _catalog([["Name", "City"], ["a", "x"], ["b", "y"], ["c", "z"]]))[1], "a workbook of text alone is not asked"
    assert "taken_rows" in kinds_record("the average fare of the 2 oldest", _catalog([["Name", "Age", "Fare"], ["a", 30.0, 7.5], ["b", 41.0, 12.0], ["c", 19.0, 8.0]]))[1], "two columns of numbers: either orders the other"
    term = round(W * (math.log(0.9) - math.log(0.05)), 4)
    assert kinds_scores({}, {"taken_rows": {"t00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_TAKEN_BY, HIGHEST): term} == {"taken_by:highest": term}
    assert kinds_scores({}, {"taken_rows": {"t01": 0.9, NONE: 0.05}}) == {coordinate(SLOT_TAKEN_BY, LOWEST): term} == {"taken_by:lowest": term}
    assert kinds_scores({}, {"taken_rows": {"t00": 0.05, "t01": 0.05, NONE: 0.9}}) == {}
    # Spend by Day: Jan 5 5, Jan 6 7, Jan 12 4, Jan 7 9, Jan 13 2, Jan 19 1, Jan 8 4: the two latest days' are 1 and 2,
    # the three latest's 1 2 4, the two earliest's 5 and 7
    yes = lambda option: (lambda question: {option: 0.9, NONE: 0.05})     # noqa: E731
    cases = (("what is the average spend of the 2 visits with the latest day", "avg", "2", "t00", 'the average of Spend of the 2 lines with the latest Day on "Visits"', ((1.5,),)),
             ("what is the total spend of the 3 most recent visits by day", "sum", "3", "t00", 'the total of Spend of the 3 lines with the latest Day on "Visits"', ((7.0,),)),
             ("what is the average spend of the 2 earliest visits by day", "avg", "2", "t01", 'the average of Spend of the 2 lines with the earliest Day on "Visits"', ((6.0,),)))
    for question, figure, count, end, line, rows in cases:
        wanted = {"form": "agg", "aggregate": figure, "answer_type": "number", "measure": "Spend", "stated_number": count}
        said, listed, transport = _all_listed(question, VISITS, _counting_rule(wanted, {"taken_rows": yes(end)}))
        assert said.kinds_asked and listed.get(line) == rows and line in _late_lines(said)[:2], (question, _late_lines(said)[:3], listed.get(line))
        assert line not in said.late_read_as and (said.kinds or line not in _served_list(said)), (question, "a kind's form on an earlier list")
        kinds_bodies = [body for body in transport.bodies if "taken_rows" in body["questions"]]
        assert len(kinds_bodies) == 1 and "taken_numbers" in kinds_bodies[0]["questions"], (question, "one kinds call, its questions together")
        plain, unread, plain_transport = _all_listed(question, VISITS, _counting_rule(wanted))
        assert line not in unread and not plain.kinds_asked, (question, "listed though the kinds call read none")
# Submissions as DataBench writes a timestamp (regress/eval_sets.py): the hours 5 6 9 16 17 20 23 9
SUBMISSIONS = [["Name", "Submitted At", "Score"],
               ["Ann", "2023-01-07 05:59:00+00:00", 1.0], ["Bo", "2023-01-07 06:00:00+00:00", 2.0], ["Cy", "2023-01-08 09:15:00+00:00", 3.0],
               ["Di", "2023-01-08 16:59:59+00:00", 4.0], ["Ed", "2023-01-09 17:00:00+00:00", 5.0], ["Flo", "2023-01-09 20:00:00+00:00", 6.0],
               ["Gus", "2023-01-10 23:30:00+00:00", 7.0], ["Kim", "2023-01-12 09:45:00+00:00", 11.0]]


def test_the_kinds_call_reads_the_time_of_day() -> None:
    """"How many respondents have a submitted at before 6 am", "... after 8 pm", "... between 9 am and 5 pm" and "which
    hour of the day has the most respondents by submitted at" were answered by a count of every line or of a day's
    (the generated sweep over DataBench's training tables, 2026-12-23: 2 of 25 right, the rest warned). Three fields
    of the kinds call, asked only of a workbook holding a column of days whose cells write a time of day: the hour a
    part of the day starts at and the hour it ends before, each an option per whole hour of the 24-hour clock (the
    question's "8 pm" or "noon" the model's to read, no word of it read by the engine), and the hours of the day as
    the groups. Each hour read likelier than none joins the reading as hour_from:<hour>, hour_before:<hour> or
    grain:hour; through the whole path each question's form is listed first or second on the kinds list with its
    answer. Negative: a workbook of bare days, of times with no day or of no day is asked none of the three, a kind
    no likelier than none adds nothing, and with the three read as none no part of the day and no hour is listed and
    the stock and late choices are asked the bodies they were."""
    from engine.program.closed import HOUR_BEFORE_OF, HOUR_BEFORE_OPTIONS, HOUR_FROM_OF, HOUR_FROM_OPTIONS, KINDS, kinds_record, kinds_scores
    from engine.program.names import GRAIN_HOUR, SLOT_GRAIN, SLOT_HOUR_BEFORE, SLOT_HOUR_FROM
    timed = {"hours_from", "hours_before", "hour_groups"}
    state, questions = kinds_record("how many respondents have a submitted at before 6 am", _catalog(SUBMISSIONS))
    assert state == {"question": "how many respondents have a submitted at before 6 am"} and timed <= set(questions)
    for rows in (VISITS, PEOPLE, ROWS):     # bare days; times of no day; no day
        assert not timed & set(kinds_record("how many visits before 6 am", _catalog(rows))[1]), rows[0]
    assert HOUR_FROM_OF == {f"f{hour:02d}": hour for hour in range(24)} and HOUR_BEFORE_OF == {f"b{hour:02d}": hour for hour in range(1, 25)}
    assert set(questions["hours_from"]["criteria"]) == {*HOUR_FROM_OF, NONE} and set(questions["hours_before"]["criteria"]) == {*HOUR_BEFORE_OF, NONE}
    assert set(questions["hour_groups"]["criteria"]) == {"h00", NONE} and all(questions[field]["instructions"] for field in timed)
    assert HOUR_FROM_OPTIONS["f20"] == "20:00, 8 pm" and HOUR_FROM_OPTIONS["f12"] == "12:00, 12 pm, noon" and HOUR_FROM_OPTIONS["f00"] == "0:00, midnight at the start of the day"
    assert HOUR_BEFORE_OPTIONS["b06"] == "6:00, 6 am" and HOUR_BEFORE_OPTIONS["b24"] == "24:00, midnight at the end of the day" and HOUR_BEFORE_OPTIONS["b13"] == "13:00, 1 pm"
    fields = [field for field, _slot, _read in KINDS]
    assert fields[fields.index("hours_from"):fields.index("hours_from") + 3] == ["hours_from", "hours_before", "hour_groups"]
    term = round(W * (math.log(0.9) - math.log(0.05)), 4)
    assert kinds_scores({}, {"hours_from": {"f20": 0.9, NONE: 0.05}}) == {coordinate(SLOT_HOUR_FROM, 20): term} == {"hour_from:20": term}
    assert kinds_scores({}, {"hours_before": {"b06": 0.9, NONE: 0.05}}) == {coordinate(SLOT_HOUR_BEFORE, 6): term} == {"hour_before:6": term}
    assert kinds_scores({}, {"hour_groups": {"h00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_GRAIN, GRAIN_HOUR): term} == {"grain:hour": term}
    assert kinds_scores({}, {"hours_from": {"f09": 0.9, NONE: 0.05}, "hours_before": {"b17": 0.9, NONE: 0.05}}) == {"hour_from:9": term, "hour_before:17": term}
    assert kinds_scores({}, {"hours_from": {"f20": 0.05, NONE: 0.9}, "hours_before": {"b06": 0.3, NONE: 0.7}, "hour_groups": {"h00": 0.5, NONE: 0.5}}) == {}
    # through the whole path, each listed among the kinds list's first two with its answer where the call reads it
    yes = lambda option: (lambda question: {option: 0.9, NONE: 0.05})     # noqa: E731
    counted = {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Submitted At"}
    cases = (
        ("how many respondents have a submitted at before 6 am", counted, {"hours_before": yes("b06")},
         'the number of lines on "Visits" where the time of Submitted At is before 6:00', ((1,),)),      # Ann's 5:59
        ("how many respondents have a submitted at between 9 am and 5 pm", counted, {"hours_from": yes("f09"), "hours_before": yes("b17")},
         'the number of lines on "Visits" where the time of Submitted At is from 9:00 up to 17:00', ((3,),)),      # Cy, Di's 16:59, Kim; not Ed's 17:00
        ("how many respondents have a submitted at after 8 pm", counted, {"hours_from": yes("f20")},
         'the number of lines on "Visits" where the time of Submitted At is from 20:00 on', ((2,),)),      # Flo, Gus
        ("which hour of the day has the most respondents by submitted at",
         {"form": "rank", "entity": "group", "direction": "highest", "aggregate": "count", "key": "Submitted At", "answer_type": "number"},
         {"hour_groups": yes("h00")}, 'the hour of the day of Submitted At with the most lines on "Visits"', ((9, 2),)),      # Cy's and Kim's
    )
    for question, wanted, kind, line, rows in cases:
        said, listed, transport = _all_listed(question, SUBMISSIONS, _counting_rule(wanted, kind))
        assert said.kinds_asked and listed.get(line) == rows and line in _late_lines(said)[:2], (question, _late_lines(said)[:3], listed.get(line))
        assert line not in said.late_read_as and (said.kinds or line not in _served_list(said)), (question, "a kind's form on an earlier list")
        kinds_bodies = [body for body in transport.bodies if "kept_groups" in body["questions"]]
        assert len(kinds_bodies) == 1 and timed <= set(kinds_bodies[0]["questions"]), question
        plain, unread, plain_transport = _all_listed(question, SUBMISSIONS, _counting_rule(wanted))
        assert line not in unread and not plain.kinds_asked, (question, "listed though the kinds call read none")
        assert not any(" the time of " in found or "hour of the day" in found for found in unread), (question, unread)
        earlier = [sent for sent, offered in _choice_bodies(transport) if not any(line in text for text in offered)]
        assert sorted(earlier) == sorted(sent for sent, _offered in _choice_bodies(plain_transport)), (question, "the stock list or the late list moved with the kinds call")
POSTINGS = [["Title", "Languages", "Openings"],
            ["Senior Analyst", "['en', 'es', 'fr']", 10.0], ["Associate Analyst", "['en']", 20.0], ["Analyst and Associate lead", "['es', 'en']", 30.0],
            ["Associate", "[]", 40.0], ["Clerk", "['fr']", 50.0], ["Data analyst, associate level", "['en', 'fr']", 70.0], ["Engineer", "['es']", 80.0]]


def test_the_kinds_call_reads_two_parts_of_one_column_and_a_lists_number_of_items() -> None:
    """The generated sweep over DataBench's training tables (2026-12-23): "how many job postings have a job title
    containing both analyst and associate" counted the titles holding "analyst" (7 hold both), "how many talks list
    both en and es in available lang" (3,915) and "how many talks have en but not es among their available lang" (90)
    were read by one of the two parts, "how many posts list test 1 without test 2 in test" was served 0 for 420, "how
    many talks have more than one item in available lang" (3,981) read no list's number of items, and "how many
    articles have nothing in keywords" (5,951 cells written "[]") counted the blank cells. The kinds call asks two
    fields more: two parts of one column's cells, both held or one without the other (both_parts, of a workbook
    holding a column of text or of lists), and a list's number of items (list_size, of one holding a column of lists),
    each joining the reading as its coordinate (both:and, both:without; length:words, the unit Words counts a list's
    items in). Through the whole path each form is listed with its answer among the kinds list's first where the call
    reads it, on no earlier list, and nowhere where it reads none; an empty list is listed beside the blank cell where
    the reading reads the list column blank. Negative: a workbook of numbers alone is asked neither field, one of text
    alone no list's size, and a field no likelier than none adds nothing."""
    from engine.program.closed import BOTH_OF, BOTH_OPTIONS, KINDS, LIST_OPTIONS, kinds_record, kinds_scores
    from engine.program.names import BOTH_AND, BOTH_WITHOUT, LENGTH_CHARACTERS, LENGTH_WORDS, SLOT_BOTH, SLOT_LENGTH
    _, questions = kinds_record("how many postings list both en and es", _catalog(POSTINGS))
    assert {"both_parts", "list_size", "text_length", "either_rows"} <= set(questions), sorted(questions)
    assert questions["both_parts"]["criteria"] == {**BOTH_OPTIONS, NONE: "no two parts of one column's cells"} and set(BOTH_OPTIONS) == {"b00", "b01"}
    assert questions["list_size"]["criteria"] == {**LIST_OPTIONS, NONE: "no count of a list's items"} and set(LIST_OPTIONS) == {"i00"}
    assert "either one of the two is enough" in questions["both_parts"]["instructions"] and "two different columns" in questions["both_parts"]["instructions"]
    assert BOTH_OF == {"b00": BOTH_AND, "b01": BOTH_WITHOUT} and ("both_parts", SLOT_BOTH, BOTH_OF) in KINDS and ("list_size", SLOT_LENGTH, {"i00": LENGTH_WORDS}) in KINDS
    texts = kinds_record("how many cities hold both a and e", _catalog(VISITS))[1]
    assert "both_parts" in texts and "list_size" not in texts, "a workbook of text holds no list to count the items of"
    numbers = kinds_record("how many hold both", _catalog([["Amount", "Price"], [1.0, 2.0], [3.0, 4.0], [5.0, 6.0]]))[1]
    assert "both_parts" not in numbers and "list_size" not in numbers, "a workbook of numbers alone is asked neither: its body is the one it was"
    term = round(W * (math.log(0.9) - math.log(0.05)), 4)
    assert kinds_scores({}, {"both_parts": {"b00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_BOTH, BOTH_AND): term} == {"both:and": term}
    assert kinds_scores({}, {"both_parts": {"b01": 0.9, NONE: 0.05}}) == {coordinate(SLOT_BOTH, BOTH_WITHOUT): term} == {"both:without": term}
    assert kinds_scores({}, {"list_size": {"i00": 0.9, NONE: 0.05}}) == {coordinate(SLOT_LENGTH, LENGTH_WORDS): term} == {"length:words": term}
    # a list's items and a text's words are one unit: it joins at the likelier of the two fields that read it
    held = kinds_scores({}, {"list_size": {"i00": 0.5, NONE: 0.1}, "text_length": {"l00": 0.9, "l01": 0.2, NONE: 0.1}})
    assert held == {coordinate(SLOT_LENGTH, LENGTH_CHARACTERS): round(W * (math.log(0.9) - math.log(0.1)), 4), coordinate(SLOT_LENGTH, LENGTH_WORDS): round(W * (math.log(0.5) - math.log(0.1)), 4)}, held
    assert kinds_scores({"x": 1.0}, {"both_parts": {"b00": 0.05, "b01": 0.05, NONE: 0.9}, "list_size": {"i00": 0.1, NONE: 0.8}}) == {"x": 1.0}

    # through the whole path
    yes = lambda option: (lambda question: {option: 0.9, NONE: 0.05})     # noqa: E731
    contains = lambda *spans: {"text_part": yes("p02"),     # noqa: E731
                               "part_text": lambda question: {**{key: 0.9 for key, span in question["criteria"].items() if span in spans}, NONE: 0.05}}
    counted = {"form": "agg", "aggregate": "count", "answer_type": "count"}
    cases = (
        ("how many postings list both en and es in languages", {**counted, "filter": "Languages"}, {"both_parts": yes("b00"), **contains("en", "es")},
         ('the number of lines on "Postings" where Languages holds "en" and holds "es"',), ((2,),)),      # ['en', 'es', 'fr'] and ['es', 'en']
        ("how many postings have a title containing both analyst and associate", {**counted, "filter": "Title"}, {"both_parts": yes("b00"), **contains("analyst", "associate")},
         ('the number of lines on "Postings" where Title holds "analyst" and holds "associate"',), ((3,),)),
        # which of the two is left out the reading does not say: both orders stand first, and the choice reads which
        ("how many postings have en but not es in languages", {**counted, "filter": "Languages", "comparison": "!="}, {"both_parts": yes("b01"), **contains("en", "es")},
         ('the number of lines on "Postings" where Languages holds "en" and does not hold "es"', 'the number of lines on "Postings" where Languages holds "es" and does not hold "en"'),
         ((2,),)),      # ['en'] and ['en', 'fr']; ['es'] the other way round
        # "one" is the number the stated-number question reads of a word
        ("how many postings have more than one item in languages", {**counted, "filter": "Languages", "comparison": ">"},
         {"list_size": yes("i00"), "stated_number": lambda question: {next(option for option, text in question["criteria"].items() if text == "1"): 0.9, NONE: 0.05}},
         ('the number of lines on "Postings" where the number of items of Languages is above 1',), ((3,),)),      # three items, two, two
    )
    for question, wanted, kind, lines, rows in cases:
        said, listed, transport = _all_listed(question, POSTINGS, _counting_rule(wanted, kind), name="Postings")
        # the part call reads "en" of the titles too ("Senior", "Engineer"): a program holding that part as well may stand first
        assert said.kinds_asked and listed.get(lines[0]) == rows and set(lines) <= set(_late_lines(said)[:2 * len(lines) + 1]), (question, _late_lines(said)[:4])
        # where the column's cells list the two texts, the pair of items stands beside the pair of parts, and no item beside a part
        items = lines[0].replace("holds", "lists").replace("does not hold", "does not list")
        assert items == lines[0] or (listed.get(items) == rows) == ("Languages holds" in lines[0]), (question, items)
        assert not any(mixed in line for line in listed for mixed in ('Languages lists "en" and holds', 'Languages holds "en" and lists', 'Languages lists "en" and does not hold', 'Languages holds "en" and does not list')), question
        assert not any(line in said.late_read_as or (not said.kinds and line in _served_list(said)) for line in lines), (question, "a kind's form on an earlier list")
        unkinded = {name: answered for name, answered in kind.items() if name not in ("both_parts", "list_size")}
        plain, unread, plain_transport = _all_listed(question, POSTINGS, _counting_rule(wanted, unkinded), name="Postings")
        assert not any(line in unread for line in lines), (question, "listed though the kinds call read none")
        # the stock choice and the late one are asked as they are with the kinds read as none (where a negation is read,
        # the kinds list is asked then too, of the part not held alone)
        earlier, plain_bodies = [sent for sent, offered in _choice_bodies(transport) if not any(line in text for line in lines for text in offered)], [sent for sent, _ in _choice_bodies(plain_transport)]
        assert set(earlier) <= set(plain_bodies) and len(earlier) == len(plain_bodies) - plain.kinds_asked == 1 + said.late_asked, (question, "the stock list or the late list moved with the kinds call")
    said, listed, _ = _all_listed(cases[2][0], POSTINGS, _counting_rule(cases[2][1], cases[2][2]), name="Postings")
    assert listed.get(cases[2][3][1]) == ((1,),), "['es'] alone holds es without en"
    # an empty list: where the reading reads the list column blank, the lines whose list has no item stand beside the
    # blank cells, which are none here (a cell written "[]" is filled)
    question, wanted = "how many postings have nothing in languages", {**counted, "filter": "Languages", "blank": "blank"}
    said, listed, _ = _all_listed(question, POSTINGS, _counting_rule(wanted, {"list_size": yes("i00")}), name="Postings")
    empty = 'the number of lines on "Postings" where the number of items of Languages is equal to 0'
    assert listed.get(empty) == ((1,),) and empty in _late_lines(said)[:2], (_late_lines(said)[:4], listed.get(empty))
    assert empty not in said.late_read_as and (said.kinds or empty not in _served_list(said)), "a form of the kinds list"
    assert listed.get('the number of lines on "Postings" where Languages is blank') == ((0,),), "the blank cell the earlier lists read stays beside it, and counts none"
def test_the_kinds_call_reads_a_bound_that_is_a_multiple_or_standard_deviations_of_a_figure() -> None:
    """The generated sweep over DataBench's training tables (2026-12-23: 1 of 20 right): "how many passengers have an
    age more than twice the average" and "how many patients have an age more than two standard deviations above the
    average" were answered with every line, "how many patients have an age of at least half the highest age" with
    'Age is at least 0.5', and "for how many passengers is the age at least double the fare" with 'Age is at least
    Fare'; "how many patients have an age within 10% of the average" with 'Age is at least 0.1'. The kinds call asks
    three more questions of a workbook holding a column of numbers: the plain multiple of a figure a bound is (a half,
    one and a half, double, three, four, five or ten times), the standard deviations a bound lies from the column's
    average (1, 2 or 3), each option read as its number under its slot, and whether a number lies within a percent of
    the average (the percent a number the reading states). Through the
    whole path each form is listed with its answer where the call reads it, on no earlier list, and nowhere where it
    reads none. Negative: of a workbook of text alone neither is asked, and a kind no likelier than none adds nothing."""
    from engine.program.closed import DEVIATIONS_OF, DEVIATIONS_OPTIONS, MULTIPLE_OF, MULTIPLE_OPTIONS, kinds_record, kinds_scores
    from engine.program.names import DEVIATION_COUNTS, MULTIPLES, SLOT_DEVIATIONS, SLOT_MULTIPLE
    questions = kinds_record("how many shops spent more than twice the average", _catalog([["Name", "Amount"], ["a", 1.0], ["b", 2.0], ["c", 3.0]]))[1]
    assert set(questions["bound_multiple"]["criteria"]) == {*MULTIPLE_OF, NONE} and tuple(MULTIPLE_OF.values()) == MULTIPLES == (0.5, 1.5, 2, 3, 4, 5, 10)
    assert set(questions["bound_deviations"]["criteria"]) == {*DEVIATIONS_OF, NONE} and tuple(DEVIATIONS_OF.values()) == DEVIATION_COUNTS == (1, 2, 3)
    assert MULTIPLE_OPTIONS["m00"] == "half the figure: 0.5 times it" and MULTIPLE_OPTIONS["m02"] == "twice the figure: double it, 2 times it" and MULTIPLE_OPTIONS["m06"] == "ten times the figure"
    assert DEVIATIONS_OPTIONS["s01"] == "1 standard deviation above or below the column's average" and DEVIATIONS_OPTIONS["s02"] == "2 standard deviations above or below the column's average"
    assert all(questions[field]["instructions"] and NONE in questions[field]["criteria"] for field in ("bound_multiple", "bound_deviations"))
    unnumbered = kinds_record("which names are more than twice as long", _catalog([["Name", "City"], ["a", "x"], ["b", "y"], ["c", "z"]]))[1]
    assert "bound_multiple" not in unnumbered and "bound_deviations" not in unnumbered
    term = round(W * (math.log(0.9) - math.log(0.05)), 4)
    assert kinds_scores({}, {"bound_multiple": {"m02": 0.9, NONE: 0.05}}) == {coordinate(SLOT_MULTIPLE, 2): term} == {"multiple:2": term}
    assert kinds_scores({}, {"bound_multiple": {"m00": 0.9, NONE: 0.05}}) == {"multiple:0.5": term} and kinds_scores({}, {"bound_multiple": {"m01": 0.9, NONE: 0.05}}) == {"multiple:1.5": term}
    assert kinds_scores({}, {"bound_deviations": {"s02": 0.9, NONE: 0.05}}) == {coordinate(SLOT_DEVIATIONS, 2): term} == {"deviations:2": term}
    assert kinds_scores({}, {"bound_multiple": {"m02": 0.05, NONE: 0.9}, "bound_deviations": {"s02": 0.05, NONE: 0.9}}) == {}
    # within a percent of the average: one option, the percent being a number the reading states
    assert set(questions["bound_within"]["criteria"]) == {"p00", NONE} and "bound_within" not in unnumbered
    assert kinds_scores({}, {"bound_within": {"p00": 0.9, NONE: 0.05}}) == {"within:share": term} and kinds_scores({}, {"bound_within": {"p00": 0.05, NONE: 0.9}}) == {}
    # through the whole path, each form among the kinds list's first two where the call reads it, on no earlier list
    yes = lambda option: (lambda question: {option: 0.9, NONE: 0.05})     # noqa: E731
    cases = (
        # Spend's numbers are 1 2 4 4 5 7 9: half the highest is 4.5, which the 5, the 7 and the 9 are at least
        ("how many visits spent at least half the highest spend", {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Spend", "comparison": ">="},
         {"own_figure": yes("o02"), "bound_multiple": yes("m00")}, 'the number of lines on "Visits" where Spend is at least 0.5 times the highest of Spend', ((3,),), VISITS),
        # their average is 32/7 and their deviation 2.76: one deviation above the average is 7.33, which the 9 alone is above
        ("how many visits spent more than one standard deviation above the average", {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Spend", "comparison": ">"},
         {"own_figure": yes("o00"), "bound_deviations": yes("s01")}, 'the number of lines on "Visits" where Spend is above the average of Spend plus 1 standard deviation', ((1,),), VISITS),
        # four times the ages are 260 244 208 236 200 280 196 240: Cy's 300, Di's 260, Gus's 500 and Al's 240 are at least them
        ("how many people have a score at least four times their age", {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": [("Score", 0.4), ("Age", 0.4)], "comparison": ">="},
         {"bound_multiple": yes("m04")}, 'the number of lines on "Visits" where Score is at least 4 times Age', ((4,),), PEOPLE),
        # within 20% of 32/7 is from 3.66 to 5.49: the two 4s and the 5
        ("how many visits spent within 20% of the average", {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Spend"},
         {"own_figure": yes("o00"), "bound_within": yes("p00")}, 'the number of lines on "Visits" where Spend is within 20% of the average of Spend', ((3,),), VISITS),
    )
    for question, wanted, kind, line, rows, sheet in cases:
        said, listed, transport = _all_listed(question, sheet, _counting_rule(wanted, kind))
        assert said.kinds_asked and listed.get(line) == rows and line in _late_lines(said)[:2], (question, _late_lines(said)[:3])
        assert line not in said.late_read_as and (said.kinds or line not in _served_list(said)), (question, "a kind's form on an earlier list")
        kinds_bodies = [body for body in transport.bodies if "kept_groups" in body["questions"]]
        assert len(kinds_bodies) == 1 and {"bound_multiple", "bound_deviations", "bound_within"} <= set(kinds_bodies[0]["questions"]), question
        plain, unread, plain_transport = _all_listed(question, sheet, _counting_rule(wanted))
        assert line not in unread and not plain.kinds_asked, (question, "listed though the kinds call read none")
        earlier = [sent for sent, offered in _choice_bodies(transport) if not any(line in text for text in offered)]
        assert sorted(earlier) == sorted(sent for sent, _offered in _choice_bodies(plain_transport)), (question, "the stock list or the late list moved with the kinds call")
    # with the figure read and no multiple, the figure itself is listed and no multiple of it
    _said, listed, _ = _all_listed(cases[0][0], VISITS, _counting_rule(cases[0][1], {"own_figure": yes("o02")}))
    assert cases[0][3] not in listed and listed.get('the number of lines on "Visits" where Spend is equal to the highest of Spend') == ((1,),), list(listed)[:5]


# --------------------------------------------------------------------------------------------------------- the path
def test_answer_reads_decodes_and_chooses_through_its_calls() -> None:
    """The reading call (and the value-set call), the said, order, tie, kinds and lines calls beside them (the order call's four
    questions: the first or last lines, a run, a median or standard deviation, a range between two numbers), then the
    choice call."""
    _use_fake_reader()
    prepared = _as_it_lies(_with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook())))
    question = "total amount for East"

    def rule(name, criteria_question, state):
        if name == "reading":
            first = next(option for option in criteria_question["criteria"] if option != NONE)
            return {first: 0.8}
        return {NONE: 0.97} if name == "row_formula" else _reading_rule(name, criteria_question, state)     # surely no figure worked out from two columns
    transport = FakeTransport(rule)
    said = _with_transport(transport, lambda: answer(question, prepared, RequestTables(prepared.catalog)))
    names = [list(body["questions"]) for body in transport.bodies]
    assert names[-1] == ["reading"] and ["said_above", "said_below"] in names and ["answer_places", "answer_unit", "figure_ratio", "figure_sign", "figure_size", "line_order", "line_run", "number_magnitude", "number_range", "rank_place", "series_figure"] in names and ["tie_rule"] in names and any("value" in called for called in names), names
    assert ["part_text", "text_part"] in names and ["weekday"] in names, "the part call and, on a workbook holding days, the weekday call"
    assert ["both_parts", "bound_deviations", "bound_multiple", "bound_within", "change_share", "column_pairs", "column_product", "column_relation", "date_extent", "either_rows", "group_average", "group_gap", "kept_groups", "month_day", "own_figure", "percentile_level", "place_held", "sheet_itself", "taken_numbers", "taken_rows", "text_length",
            "week_groups"] in names, "the kinds call, its three questions of days on a workbook holding days and its two of numbers on one holding two columns of them"
    assert ["magnitude_alone", "written_blank", "written_magnitude"] in names, "the written call: what the reading call leaves unread, of the question alone"
    assert ["each_by", "each_item", "line_kept", "line_pair", "line_step", "pair_first", "pair_second", "stated_share"] in names and ["absence"] in names, "the lines call and the absence call"
    assert not any("line_amount" in called for called in names), "no amount call of a workbook with one column of numbers"
    assert ["held_thing", "held_when", "held_whose"] in names, "the holding call: whether the sheet holds the thing, the time and the ones asked about"
    assert ["compared_word"] in names, "the compared call of a question that writes no number in digits: what one written as a word says"
    assert ["denied", "limit", "several", "time_groups", "whole_order"] in names, "the sorted call: whether all of them are asked for in order, whether the question asks by a denial, whether it holds several figures of one thing to one limit, whether it asks for several figures, and, of a workbook holding days, for the weeks, quarters, half years or decades"
    assert ["length_first", "length_rest", "own_day", "row_length", "rows_apart", "stretch_first", "stretch_last", "time_unit", "timed_word", "word_number", "year_part"] in names, "the clock call of a workbook holding days, whose lines hold a year and a day"
    assert len(names) in (15, 16), names
    assert said.listed_rows and said.probabilities is not None and len(said.probabilities) == min(len(said.listed_rows), CHOOSE_K) + 1
    assert said.listed_answers == tuple(answer_key(rows) for rows in said.listed_rows)
    expected = choose_answer(said.probabilities, said.listed_answers)
    assert said.kind == expected.kind and said.rows == said.listed_rows[expected.pick] and said.read_as == said.listed_read_as[expected.pick]
    assert said.tokens == 7 * len(transport.bodies)
    assert ((240.5,),) in said.listed_rows, "the sum of Amount for East is listed"
    assert len(said.listed_programs) == len(said.listed_rows) and said.pick == expected.pick and said.runner_up == expected.runner_up
    assert said.program is said.listed_programs[said.pick]


def test_an_answer_carries_one_of_four_marks_from_the_engine_alone() -> None:
    """Owner, 2026-11-27: "never ever wait for neon to show engine's answer. Always show engine's answer immediately
    ... and show only icons for: Very likely correct, likely Correct, likely Wrong, Very likely Wrong." The mark is the
    level of the fitted formula's probability that the answer is right (engine/program/mark.py, here on the choice's
    mass alone: _marks_on_mass), known the moment the answer is: very likely correct from the cut ``sure`` up, likely
    correct from ``flag``, likely wrong below it or where another answer's reading reads alike, very likely wrong below
    ``erred``. No other model is asked about an
    answer: the path makes its Decisions calls, the choice last, and the answer holds nothing pending. Until
    2026-11-27 a second judge (Gemini 4 Neon) settled the mark after the answer and the question box waited for it,
    a median 4.8 s and up to 15 s at release b47c950e's gate."""
    _marks_on_mass()
    answers = ["a", "a", "b", "c"]

    def marked(probabilities, lines=()):
        choice = choose_answer(probabilities, answers[:len([key for key in probabilities if key != NONE])] if lines else answers, lines)
        return choice.kind, choice.sure

    assert T_ERR < T_FLAG < T_SURE < 1
    assert marked({"r00": 0.6, "r01": 0.37, "r02": 0.02, NONE: 0.01}) == (ANSWERED, True), "0.97: very likely correct"
    assert marked({"r00": 0.5, "r01": 0.451, "r02": 0.03, NONE: 0.019}) == (ANSWERED, True), "0.951: from the cut sure up"
    assert marked({"r00": 0.6, "r01": 0.32, "r02": 0.05, NONE: 0.03}) == (ANSWERED, False), "0.92: likely correct"
    assert marked({"r00": 0.5, "r01": 0.2, "r02": 0.2, NONE: 0.1}) == (ANSWERED, False), "0.70: likely correct"
    assert marked({"r00": 0.3, "r01": 0.2, "r02": 0.3, "r03": 0.1, NONE: 0.1}) == (WARNED, False), "0.50: likely wrong"
    assert marked({"r00": 0.2, "r02": 0.1, NONE: 0.7}) == (ERRED, False), "0.20: very likely wrong"
    assert marked({"r00": 0.3, "r02": 0.3, "r03": 0.3, NONE: 0.1}) == (ERRED, False), "0.30: very likely wrong"
    same_words = ['the total of Amount on "orders"', 'the total of Amount on "orders"']
    alike = choose_answer({"r00": 0.95, "r01": 0.04}, ["a", "b"], same_words)
    assert (alike.kind, alike.sure) == (WARNED, False), "two readings worded alike: likely wrong however sure the choice"

    _use_fake_reader()
    prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook()))

    def rule(name, criteria_question, state):     # the choice holds its first listing likeliest
        if name == "reading":
            return {next(option for option in criteria_question["criteria"] if option != NONE): 0.97}
        return _reading_rule(name, criteria_question, state)

    transport = FakeTransport(rule)
    given = _with_transport(transport, lambda: answer("total amount for East", prepared, RequestTables(prepared.catalog)))
    assert (given.kind, given.sure) == (ANSWERED, True) and given.rows and given.read_as
    assert [list(body["questions"]) for body in transport.bodies if "held_thing" not in body["questions"]][-1] == ["reading"], \
        "the choice is the path's last call: whether the sheet holds what is asked is read beside, of the question alone"
    assert not hasattr(given, "awaited") and not hasattr(llm, "JUDGE_TRANSPORT") and not hasattr(llm, "judge"), \
        "no other model is asked about an answer"


def test_a_yes_two_layouts_agree_on_is_served_in_the_decided_ones_words() -> None:
    """Where another layout of the tables decides on the answer the sheet's own layout gave, that answer stands, decided. A
    yes or a no two readings give alike by chance: "has the fertility rate gone down every single year since 2008" was
    answered yes in the words of the undecided reading, whether every line kept also has Year at least 2008 (the
    generated sweep, 2026-12-25), so there the decided one is served. Contrast: a figure both read, and two answers apart."""
    import engine.program.answer as path
    catalog = _catalog()
    t, region, amount = catalog.tables[0].id, Col(catalog.tables[0].id, 0), Col(catalog.tables[0].id, 2)
    east = (Equals(region, "east"),)
    check, figure = Check(ANY, Agg(COUNT, None, t, east)), Agg(SUM, amount, t, east)

    def given(kind, program, key, words, mark):
        return path.Answer(kind=kind, program=program, rows=((key,),), read_as=words, mass=mark, uncertain=(), listed_read_as=(words,), listed_rows=(((key,),),), listed_answers=(key,),
                           probabilities={}, tokens=1, listed_programs=(program,), pick=0, mark=mark)

    def served(own, other):
        ways = {"": own, "by column": other}
        real, path._answered = path._answered, lambda question, prepared, tables, active_sheet=None, asked=None: ways[prepared.way]
        try:
            laid = path.Prepared(catalog, None, (), way="by column")
            return path.answer("did it", path.Prepared(catalog, None, (), arranged={laid.way: laid}), RequestTables(catalog))
        finally:
            path._answered = real

    yes = served(given(ERRED, check, "True", "every line kept is itself", 0.1), given(ANSWERED, check, "True", "every change is below 0", 0.9))
    assert (yes.kind, yes.read_as, yes.mark) == (ANSWERED, "every change is below 0", 0.9)
    total = served(given(ERRED, figure, "240.5", "the total as it lies", 0.1), given(ANSWERED, figure, "240.5", "the total by column", 0.9))
    assert (total.kind, total.read_as, total.mark) == (ANSWERED, "the total as it lies", 0.9), "a figure read twice stands in the sheet's own layout"
    apart = served(given(ERRED, figure, "1", "the total as it lies", 0.1), given(ANSWERED, figure, "240.5", "the total by column", 0.9))
    assert apart.read_as == "the total by column"


def test_a_failed_call_reaches_the_caller() -> None:
    _use_fake_reader()
    prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook()))

    def down(payload):
        raise llm.LLMUnavailable("down")
    try:
        _with_transport(down, lambda: answer("total amount for East", prepared, RequestTables(prepared.catalog)))
    except llm.LLMUnavailable:
        return
    raise AssertionError("an unavailable API was not reported")


KILLED = [["Weapon", 2011.0, 2012.0, 2013.0, 2014.0, 2015.0, 2016.0], ["Handguns", 900.0, 870.0, 910.0, 880.0, 905.0, 940.0], ["Rifles", 320.0, 410.0, 290.0, 450.0, 470.0, 380.0],
          ["Shotguns", 120.0, 95.0, 105.0, 110.0, 90.0, 130.0], ["Knives", 610.0, 640.0, 590.0, 700.0, 655.0, 620.0]]


def test_a_finished_answer_outlives_a_failed_later_call() -> None:
    """An answer the reading and the choice had given was lost where a call that could only have marked it again was left
    unanswered: the question ended in "unavailable" (the review of 2026-12-25). Whether the sheet holds what is asked,
    another layout of its tables and what Yes says are asked beside or after an answer that stands without them: where
    such a call fails the answer is the one it was, and where it is what Yes says, at half its mark, since which way round
    it is asked is then unheard. Contrastive: a question whose own reading or whose choice the API did not make is not
    answered. Negative: a fault that is no outage is hidden by none of this."""
    import engine.program.answer as path

    class Failing(FakeTransport):
        """A transport that leaves the calls ``down`` holds for unanswered, or raises ``fault`` on them."""

        def __init__(self, rule, down, fault):
            super().__init__(rule)
            self.down, self.fault, self.failed = down, fault, 0

        def __call__(self, payload):
            if self.down(json.loads(payload.decode("utf-8"))):
                self.failed += 1
                raise self.fault
            return super().__call__(payload)

    def ask(question, prepared, rule, down=lambda body: False, fault=llm.LLMUnavailable("down")):
        """(the answer, or the error in its place, how many calls failed)"""
        transport = Failing(rule, down, fault)
        try:
            return _with_transport(transport, lambda: answer(question, prepared, RequestTables(prepared.catalog))), transport.failed
        except (llm.LLMUnavailable, ZeroDivisionError) as error:
            return error, transport.failed
    asks = lambda name: lambda body: name in body["questions"]     # noqa: E731
    _use_fake_reader()
    killed = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(KILLED, name="Killed")))
    question = "in how many of the years did rifles kill more than 400 people"
    reads = _counting_rule({"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count", "filter": "Rifles"}, _compared({"400": OVER}))

    def chooses(name, asked, state):
        """The years counted, where a list holds that, and of a list that does not none of them likelier than not."""
        if name != "reading":
            return reads(name, asked, state)
        years = _option(asked, "where Rifles is above 400")
        return {years: 0.9, NONE: 0.05} if years else {next(option for option in asked["criteria"] if option != NONE): 0.3, NONE: 0.6}
    # another layout's call, and the holding call
    served, _failed = ask(question, killed, chooses)
    assert (served.kind, served.read_as, served.rows) == (ANSWERED, 'the number of lines on "Killed by column" where Rifles is above 400', ((3,),)), (served.kind, served.read_as, served.rows)
    own, _failed = ask(question, _as_it_lies(killed), chooses)
    assert own.kind != ANSWERED and own.read_as != served.read_as, (own.kind, own.read_as)
    unread, failed = ask(question, killed, chooses, lambda body: "Killed by column" in body["input"])
    assert failed and isinstance(unread, path.Answer), unread
    assert (unread.kind, unread.read_as, unread.rows, unread.mark) == (own.kind, own.read_as, own.rows, own.mark), unread
    unheld, failed = ask(question, killed, chooses, asks("held_thing"))
    assert failed == 1 and isinstance(unheld, path.Answer), unheld
    assert (unheld.kind, unheld.read_as, unheld.rows, unheld.mark, unheld.unheld) == (served.kind, served.read_as, served.rows, served.mark, ""), unheld
    assert unheld.tokens == served.tokens - 7, (unheld.tokens, served.tokens)
    # one layout's call down and another's not: the other is weighed as it would be
    laid = killed.arranged["by column"]

    def given(question, prepared, tables, active_sheet=None, asked=None):
        """Each layout's answer as it was, but that the layout by headings is down."""
        if prepared.way == "by heading":
            raise llm.LLMUnavailable("down")
        return served if prepared.way else own
    real, path._answered = path._answered, given
    try:
        both, _failed = ask(question, replace(killed, arranged={"by heading": replace(laid, way="by heading"), "by column": laid}), chooses)
    finally:
        path._answered = real
    assert (both.kind, both.read_as, both.rows) == (served.kind, served.read_as, served.rows), both
    # what Yes says
    orders = _as_it_lies(_with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook([["Order", "Region"], ["A1", "east"], ["A2", "south"], ["A3", "east"], ["A4", "west"], ["A5", "south"]], name="Visits"))))
    denies = "aren't there any orders from the east"

    def yes_rule(name, asked, state):
        if name in ("denied", "yes_says"):
            return {"q00": 0.95, NONE: 0.05} if name == "denied" else {NONE: 0.97}
        if name == "quantifier":
            return {next(option for option, said in asked["criteria"].items() if said == "no"): 0.8}
        if name == "reading":
            return {_option(asked, 'whether there is no line on "Visits" where Region is "east"'): 0.9, NONE: 0.05}
        return _counting_rule({"form": "check", "answer_type": "yes_no", "filter": "Region", "value": "'east'"}, {})(name, asked, state)
    heard, _failed = ask(denies, orders, yes_rule)
    assert (heard.kind, heard.read_as, heard.rows) == (ANSWERED, 'whether there is no line on "Visits" where Region is "east"', (("False",),)), (heard.kind, heard.read_as, heard.rows)
    halved, failed = ask(denies, orders, yes_rule, asks("yes_says"))
    assert failed == 1 and isinstance(halved, path.Answer), halved
    assert (halved.read_as, halved.rows, halved.program) == (heard.read_as, heard.rows, heard.program), halved
    assert abs(halved.mark - heard.mark / 2) < 1e-9 and halved.kind != ANSWERED, (halved.mark, heard.mark, halved.kind)
    # the question's own reading and its choice, and a fault that is no outage
    for asked, prepared, rule in ((question, killed, chooses), (denies, orders, yes_rule)):
        for call in ("form", "reading"):
            said, failed = ask(asked, prepared, rule, asks(call))
            assert failed and isinstance(said, llm.LLMUnavailable), (asked, call, said)
    for asked, prepared, rule, call in ((question, killed, chooses, asks("held_thing")), (question, killed, chooses, lambda body: "Killed by column" in body["input"]), (denies, orders, yes_rule, asks("yes_says"))):
        said, failed = ask(asked, prepared, rule, call, ZeroDivisionError("a fault of the engine's own"))
        assert failed and isinstance(said, ZeroDivisionError), (asked, said)


def test_months_under_a_years_heading_are_read_and_are_no_values() -> None:
    """The month words of lines under a heading that names a year are read once for the workbook ("--MM"), the workbook
    compiled again gives each line its heading's year in a period column, and neither that column nor the label cells
    it was read from offers its month as a value: "April through June of 2024" read "Period is April" and summed April
    alone (fresh dev FD-0222, 2026-11-29)."""
    months = {"january": "o01", "february": "o02", "march": "o03"}
    rows = [["Period", "Coal"], ["Annual Totals"], [2023.0, 100.0], ["Year 2023"], ["January", 10.0], ["February", 11.0], ["March", 12.0],
            ["Year 2024"], ["January", 13.0], ["February", 14.0], ["March", 15.0]]

    def rule(name, question, state):
        if name.startswith("c"):
            return {"other": 0.95}     # the column of years and month words holds no dates written as text
        word = question["instructions"].split('"')[1].casefold()
        return {months[word]: 0.9} if word in months else {NONE: 0.9}
    transport = FakeTransport(rule)
    workbook = _workbook(rows)
    catalog = Catalog.from_model(compile_workbook(workbook))
    typed = _with_transport(transport, lambda: typed_dates(catalog))
    assert typed == {"January": "--01", "February": "--02", "March": "--03"}
    retyped = Catalog.from_model(compile_workbook(workbook, typed))
    table = retyped.tables[0]
    position = next(c.position for c in table.columns if c.name == "Period #§")
    assert [day for day in table.days[position] if day] == ["2023-01-01", "2023-02-01", "2023-03-01", "2024-01-01", "2024-02-01", "2024-03-01"]
    values = index_of(table).value_lines
    assert not values[position] and "january" not in values[0]
    # "Annual Totals" stands alone where the years' headings stand: a band over the year's line, no value (2026-12-01)
    assert "annual totals" not in values[0] and [line.section for line in table.lines][0] == ("Annual Totals",)


def test_a_run_of_months_is_the_range_between_its_ends() -> None:
    """The period question takes one choice, and "from January through June of 2025" names two months: June alone was
    read (fresh dev FD-0243, 2026-11-29). The run's first and last month are asked beside it, and the relation is asked
    where the question writes a year and no day number; under "between" they are one range."""
    rows = [["When", "Amount"], ["2025-01-15", 1.0], ["2025-03-15", 2.0], ["2025-07-15", 3.0]]
    catalog = Catalog.from_model(compile_workbook(_workbook(rows)))
    question = "total amount from January through June of 2025"
    scores = {coordinate(SLOT_PERIOD, "2025"): 1.0}
    questions = {}
    periods = stated_period_question(questions, scores, catalog, question)
    assert written_day_questions(questions, question, scores, catalog) == {}
    assert {"stated_period", "run_first", "run_last", "date_relation"} <= set(questions)
    first = next(option for option, text in questions["run_first"]["criteria"].items() if text == "2025-01")
    last = next(option for option, text in questions["run_last"]["criteria"].items() if text == "2025-06")
    record = ReadingRecord({}, questions, {}, {}, periods, {}, {}, False, ())
    fields = {"run_first": {first: 0.9, NONE: 0.05}, "run_last": {last: 0.9, NONE: 0.05}, "date_relation": {"between": 0.9, NONE: 0.05},
              "stated_period": {NONE: 0.9}}
    assert coordinate(SLOT_PERIOD, "2025-01-01..2025-06-30") in composed_period_scores(scores, record, fields)
    on = {**fields, "date_relation": {"on": 0.9, NONE: 0.05}}
    assert coordinate(SLOT_PERIOD, "2025-01-01..2025-06-30") not in composed_period_scores(scores, record, on), "no run without between"


def test_two_years_under_between_are_one_range() -> None:
    """"Total milk output for all fourth quarters from 2020 to 2024" (fresh dev FD-0430, 2026-12-01): the period
    question read 2020-q4 and 2024-q4 under none, the relation question read between, and the reading's own years,
    2020 and 2024, stood apart; no condition kept the years between. Under between, when the period question names
    fewer than two periods, the years the reading holds are the range's ends; a column of year numbers reads it as the
    years it holds. With one year, or with a relation other than between, nothing is composed."""
    rows = [["Year", "Value"], [2019, 1.0], [2020, 2.0], [2022, 3.0], [2024, 4.0], [2025, 5.0]]
    catalog = Catalog.from_model(compile_workbook(_workbook(rows)))
    question = "total value from 2020 to 2024"
    scores = {coordinate(SLOT_PERIOD, "2020"): 0.9, coordinate(SLOT_PERIOD, "2024"): 0.9}
    questions = {}
    periods = stated_period_question(questions, scores, catalog, question)
    record = ReadingRecord({}, questions, {}, {}, periods, {}, {}, False, ())
    fields = {"date_relation": {"between": 0.75, NONE: 0.19}, "stated_period": {NONE: 0.9}}
    span = coordinate(SLOT_PERIOD, "2020-01-01..2024-12-31")
    assert span in composed_period_scores(scores, record, fields)
    assert span not in composed_period_scores(scores, record, {**fields, "date_relation": {"on": 0.9, NONE: 0.05}}), "no range without between"
    assert span not in composed_period_scores({coordinate(SLOT_PERIOD, "2020"): 0.9}, record, fields), "one year is no range"


def test_text_dates_are_typed_when_the_workbook_loads() -> None:
    """A column of dates written with a month word is typed by one column question and one month question per word, and
    the workbook compiled again reads those cells as days."""
    months = {"Mar": "o03", "Jun": "o06"}
    rows = [["Shipped", "Amount"], ["Mar 5 2024", 10.0], ["Jun 17 2024", 20.0], ["Mar 30 2023", 5.0]]

    def rule(name, question, state):
        if name.startswith("c"):
            return {"date": 0.95}
        if name.startswith("s") or "values" in state:     # the scale and group calls prepare asks beside the dates
            return {}
        word = question["instructions"].split('"')[1]
        return {months[word]: 0.9} if word in months else {NONE: 0.9}
    transport = FakeTransport(rule)
    workbook = _workbook(rows)
    catalog = Catalog.from_model(compile_workbook(workbook))
    assert not any(catalog.tables[0].days[0]), "the compiler alone leaves them as text"
    typed = _with_transport(transport, lambda: typed_dates(catalog))
    assert typed == {"Mar 5 2024": "2024-03-05", "Jun 17 2024": "2024-06-17", "Mar 30 2023": "2023-03-30"}
    assert [list(body["questions"]) for body in transport.bodies] == [["c000"], ["waa", "wab"]]
    retyped = Catalog.from_model(compile_workbook(workbook, typed))
    assert retyped.tables[0].days[0] == ["2024-03-05", "2024-06-17", "2023-03-30"]
    _use_fake_reader()
    prepared = _with_transport(FakeTransport(rule), lambda: prepare(workbook))
    assert prepared.typed == typed and all(prepared.catalog.tables[0].days[0])


def test_dates_typed_on_one_tab_compile_that_tab_alone_again() -> None:
    """Once the workbook's text dates are typed, only a tab holding a typed text is compiled again (compile_workbook's
    before, grid.reads_typed): every other tab's model is the first compile's own object, and the workbook's model is
    the one a whole second compile gives. prepare compiles the dated tab twice and the other once: the first compile in
    its program_compile span, the second in program_compile_again, its [timing] line counting the one tab compiled again
    and the three texts typed (B1, 2026-12-17: production's two compiles of TripAdvisor were one count, n=2)."""
    import engine.sheet as sheet
    from engine import request_timing
    months = {"Mar": "o03", "Jun": "o06"}
    rows = [["Shipped", "Amount"], ["Mar 5 2024", 10.0], ["Jun 17 2024", 20.0], ["Mar 30 2023", 5.0]]
    stock_tab = {"name": "Stock", "rows": [["Item", "Count"], ["Pens", 4.0], ["Ink", 7.0], ["Paper", 2.0]]}

    def rule(name, question, state):
        if name.startswith("c"):
            return {"date": 0.95}
        if name.startswith(("s", "line_", "person_")) or "values" in state:     # the scale, group and name calls prepare asks beside the dates
            return {}
        word = question["instructions"].split('"')[1]
        return {months[word]: 0.9} if word in months else {NONE: 0.9}
    workbook = _workbook(rows, more=[stock_tab])
    first = compile_workbook(workbook)
    typed = _with_transport(FakeTransport(rule), lambda: typed_dates(Catalog.from_model(first)))
    assert typed == {"Mar 5 2024": "2024-03-05", "Jun 17 2024": "2024-06-17", "Mar 30 2023": "2023-03-30"}, typed
    again = compile_workbook(workbook, typed, before=first)
    assert again.tabs[1] is first.tabs[1] and again.tabs[0] is not first.tabs[0]
    assert again == compile_workbook(workbook, typed) and again != first
    assert Catalog.from_model(again).tables[0].days[0] == ["2024-03-05", "2024-06-17", "2023-03-30"]
    assert compile_workbook(workbook, {}, before=first).tabs == first.tabs, "nothing typed: every tab as it was"
    given = compile_workbook(workbook)
    kept = given.tabs[1]
    assert compile_workbook(workbook, typed, before=given, release=True) == again, "given up, the same model"
    assert given.tabs == [None, kept] and given.families == [], "the tab compiled again left before; the other kept"
    first = again = given = kept = None     # held no more: the count below sees prepare's models alone
    # prepare gives its first model up to the compile again: when a tab is compiled again, no model of it is held
    # (Coffee's first model, 0.52 GiB, and its catalog, 0.25 GiB, were held through its second compile)
    import gc
    from engine.sheet.model import TabModel
    compiled, held_then = [], []
    held = sheet.compile_tab

    def compile_tab(tab, typed=None, groups=None, roles=None, lists=None, suffixes=None, times=None, kept=(), headings=(), summed=None):
        if tab.name in compiled:
            gc.collect()
            held_then.append(sum(1 for o in gc.get_objects() if type(o) is TabModel and o.name == tab.name))
        compiled.append(tab.name)
        return held(tab, typed, groups, roles, lists, suffixes, times, kept, headings, summed)
    sheet.compile_tab = compile_tab
    token = request_timing.begin("test-dates-retyped")
    try:
        _use_fake_reader()
        prepared = _with_transport(FakeTransport(rule), lambda: prepare(workbook))
        counters = dict(request_timing._CTX.get().counters)
    finally:
        request_timing.end(token)
        sheet.compile_tab = held
    compiles = {name: counters.get(name) for name in ("program_compile_n", "program_compile_again_n", "program_compile_again_tabs",
                                                       "dates_typed", "group_columns")}
    assert compiled[:3] == ["Orders", "Stock", "Orders"] and all(name.startswith(("Orders ", "Stock ")) for name in compiled[3:]), "then each tab as it is laid out anew"
    assert compiles == {
        "program_compile_n": 1, "program_compile_again_n": 1, "program_compile_again_tabs": 1, "dates_typed": 3,
        "group_columns": 0}, (compiled, compiles)
    assert held_then == [0], held_then
    assert prepared.typed == typed and all(prepared.catalog.tables[0].days[0])


def test_a_stretch_of_days_is_the_day_it_begins_and_two_short_figures_a_day_and_its_year() -> None:
    """"February 23 – March 6, 1836" among a war's days was left a text, and "how many battles were there in 1836" was 5 for
    6 with no warning (WikiTableQuestions csv/204-csv/429.csv); a season's fairs "14–17 Jan" had no month and no order; and
    neither had the days a sheet's program writes into a CSV, "25-Sep-24" (2026-12-25). Contrastive: a column of terms
    stays texts, each being as much its end as its beginning."""
    months = {"February": "02", "March": "03", "April": "04", "December": "12", "January": "01", "Aug": "08", "Sep": "09", "Oct": "10", "Jan": "01"}
    asked = []

    def read(texts):
        def rule(name, question, state):
            asked.append(name)
            if name.startswith("c"):
                return {"date": 0.95}
            word = question["instructions"].split('"')[1] if question["instructions"].startswith("The word") else ""
            return {f"o{months[word]}": 0.9} if word in months else {"day": 0.9} if name == "number" else {NONE: 0.9}
        catalog = Catalog.from_model(compile_workbook(_workbook([["Event", "Days"], *([f"event {at}", text] for at, text in enumerate(texts))])))
        return _with_transport(FakeTransport(rule), lambda: typed_dates(catalog))
    battles = ["March 2, 1836", "February 23 –\nMarch 6, 1836", "March 19–20, 1836", "April 21, 1836", "December 28 – January 3, 1837"]
    assert read(battles) == {"March 2, 1836": "1836-03-02", "February 23 – March 6, 1836": "1836-02-23", "March 19–20, 1836": "1836-03-19", "April 21, 1836": "1836-04-21", "December 28 – January 3, 1837": "1836-12-28"}
    fairs = ["5–9 Sep", "28 Aug–1 Sep", "2 Oct", "4–6 Oct"]
    assert read(fairs) == {"5–9 Sep": "--09-05", "28 Aug–1 Sep": "--08-28", "2 Oct": "--10-02", "4–6 Oct": "--10-04"}, "of a year the sheet does not say"
    assert read(["Jan 4-7", "Aug 28th - 30th", "Sep 5/6*"]) == {"Jan 4-7": "--01-04", "Aug 28th - 30th": "--08-28", "Sep 5/6*": "--09-05"}
    orders = ["25-Sep-24", "3-Oct-24", "17 Oct 24", "Jan 2, 25", "Sep 5 '99", "3–5 Oct 24"]
    assert read(orders) == {"25-Sep-24": "2024-09-25", "3-Oct-24": "2024-10-03", "17 Oct 24": "2024-10-17", "Jan 2, 25": "2025-01-02", "Sep 5 '99": "1999-09-05", "3–5 Oct 24": "2024-10-03"}
    assert "number" not in asked, "which of two figures is the year needs no question, nor what a run's figure is"
    # one figure beside a month may be either, and is asked about; an hour after a day is no year
    assert read(["Oct 22", "Sep 21", "Jan 23"]) == {"Oct 22": "--10-22", "Sep 21": "--09-21", "Jan 23": "--01-23"} and asked.count("number") == 1
    assert read(["5 Sep 10 am", "6 Sep 9", "7 Sep 11 am"]) == {}
    assert read(["1 March – 23 Oct", "2 – 20 February", "4 April to 6 December", "6 Sep- 30 Sep"]) == {"1 March – 23 Oct": "--03-01", "2 – 20 February": "--02-02", "4 April to 6 December": "--04-04", "6 Sep- 30 Sep": "--09-06"}, "whatever stands between"
    assert read(["March 2, 1836", "April 21, 1836", "March – 6 April 1836", "March, April or December 1836"]) == {"March 2, 1836": "1836-03-02", "April 21, 1836": "1836-04-21"}, "a day of the second month, and three months"
    terms = ["2 March 1836 – 6 April 1839", "7 April 1839 – 3 January 1841", "4 January 1841 – 9 February 1843", "10 February 1843 – 1 April 1843"]
    assert read(terms) == {}, "no line of it alone is a day either"
    assert read([*battles, terms[0]])[terms[0]] == "1836-03-02", "one that lasts, among days"


def test_digit_dates_ask_the_order_only_when_the_column_never_shows_it() -> None:
    rows = [["When", "Amount"], ["01/02/2024 - 12:00", 1.0], ["03/04/2024 - 12:00", 2.0], ["05/06/2024 - 12:00", 3.0]]
    transport = FakeTransport(lambda name, question, state: {"date": 0.9} if name.startswith("c") else {"day": 0.8} if name == "order" else {})
    catalog = Catalog.from_model(compile_workbook(_workbook(rows)))
    typed = _with_transport(transport, lambda: typed_dates(catalog))
    assert typed["01/02/2024 - 12:00"] == "2024-02-01" and [list(body["questions"]) for body in transport.bodies] == [["c000"], ["order"]]
    shown = [["When", "Amount"], ["01/02/2024 - 12:00", 1.0], ["25/06/2024 - 12:00", 2.0], ["05/06/2024 - 12:00", 3.0]]
    transport = FakeTransport(lambda name, question, state: {"date": 0.9} if name.startswith("c") else {})
    catalog = Catalog.from_model(compile_workbook(_workbook(shown)))
    typed = _with_transport(transport, lambda: typed_dates(catalog))
    assert typed["01/02/2024 - 12:00"] == "2024-02-01" and typed["25/06/2024 - 12:00"] == "2024-06-25", "the 25 says the day comes first"
    assert len(transport.bodies) == 1, "no order question"
    year_first = [["When", "Amount"], ["1999/07/01", 1.0], ["2001/12/25", 2.0], ["2003/01/09", 3.0]]
    transport = FakeTransport(lambda name, question, state: {"date": 0.9} if name.startswith("c") else {})
    catalog = Catalog.from_model(compile_workbook(_workbook(year_first)))
    assert _with_transport(transport, lambda: typed_dates(catalog)) == {"1999/07/01": "1999-07-01", "2001/12/25": "2001-12-25", "2003/01/09": "2003-01-09"}


def test_days_whose_table_shows_no_order_take_the_workbooks_or_the_one_the_api_is_sure_of() -> None:
    """A rota's week of 4 to 8 May ("04/05/2026" to "08/05/2026") was the fifth of five months, and "how many hours on 5 May"
    held one day of it by luck alone (2026-12-25): no cell of the week says which comes first. Another week's tab does; where
    none does the API is asked once for the workbook, and only a sure answer turns the days from month first, since over a
    list that shows nothing it says about a half either way."""
    week = [["Day", "Name"], ["04/05/2026", "Ann"], ["05/05/2026", "Bo"], ["06/05/2026 09:00", "Cy"], ["08/05/2026*", "Di"]]
    later = [["Day", "Name"], ["11/05/2026", "Ann"], ["12/05/2026", "Bo"], ["13/05/2026", "Cy"], ["15/05/2026", "Di"]]
    turned = {"04/05/2026": "2026-05-04", "06/05/2026 09:00": "2026-05-06", "08/05/2026*": "2026-05-08"}

    def read(*tabs, day=None):
        transport = FakeTransport(lambda name, question, state: {"day": day, "month": 1 - day} if name == "order" else {})
        catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": f"Week {at}", "rows": rows} for at, rows in enumerate(tabs)]})))
        return _with_transport(transport, lambda: typed_dates(catalog)), [body for body in transport.bodies if "order" in body["questions"]]
    assert read(week, later) == (turned, []), "the other week's 13 says the day comes first"
    typed, asked = read(week, day=0.9)
    assert typed == turned and len(asked) == 1 and json.loads(asked[0]["input"][len("STATE:\n"):])["column examples"] == list(turned)
    assert read(week, day=0.6)[0] == {} and read(week, day=0.1)[0] == {}, "not sure, or sure of the month: read as they were"
    american = [["Day", "Name"], ["05/11/2026", "Ann"], ["05/13/2026", "Bo"]]
    assert read(week, american) == ({}, []) and read(later) == ({}, []) and read([["Day", "Name"], ["2026-05-04", "Ann"], ["2026-05-05", "Bo"]]) == ({}, [])


def test_a_long_column_of_days_in_digits_is_read_by_rule() -> None:
    """A price of every day for eight years writes each as "2015/07/01". A column of more than 2,000 different texts was
    left as it is, so the prices had no days (2026-12-25): the limit is that of cells that name a month by a word, each
    of whose words is asked about, and digits are parsed by rule."""
    from datetime import date, timedelta
    days = [date(2015, 7, 1) + timedelta(days=at) for at in range(2900)]
    prices = [["Day", "Price"], *([f"{day.year}/{day.month:02d}/{day.day:02d}", 1.5] for day in days)]
    transport = FakeTransport(lambda name, question, state: {"date": 0.95} if name.startswith("c") else {})
    catalog = Catalog.from_model(compile_workbook(_workbook(prices)))
    typed = _with_transport(transport, lambda: typed_dates(catalog))
    assert typed == {row[0]: day.isoformat() for row, day in zip(prices[1:], days)} and [list(body["questions"]) for body in transport.bodies] == [["c000"]]
    worded = [["Received", "Agent"], *([f"May {1 + at % 28}, 2023 {at // 60}:{at % 60:02d} x{at}", "Ann"] for at in range(2100))]
    catalog = Catalog.from_model(compile_workbook(_workbook(worded)))
    assert _with_transport(FakeTransport(lambda name, question, state: {"date": 0.95} if name.startswith("c") else {"o05": 0.9}), lambda: typed_dates(catalog)) == {}, "as before"


def test_a_batch_another_run_is_writing_is_read_to_its_last_whole_line() -> None:
    """Two runs on one checkout share the recorded answers: one reads every batch while another appends to its own. On
    2026-11-24 a run started while the dev gate was writing, read a half-written last line, and failed all 180 of its
    questions with a JSON error. A line not yet ended is a write in progress and is read once it is whole."""
    import tempfile
    from regress import eval_sets
    with tempfile.TemporaryDirectory() as folder:
        from pathlib import Path
        Path(folder, "batch.jsonl").write_bytes(b'{"hash": "a1", "answers": {}, "tokens": 3}\n{"hash": "b2", "answ')
        store = eval_sets.CallStore(Path(folder))
        assert store.get("a1") == {"answers": {}, "tokens": 3} and store.get("b2") is None


def test_packing_a_batch_again_keeps_what_was_packed() -> None:
    """On 2026-11-24 the calls were packed while a long run was still writing its batch: the run started the plain file
    again, and packing it later would have replaced the packed lines with the new ones alone. Packing adds to them."""
    import gzip
    import tempfile
    from pathlib import Path
    from regress import eval_sets
    with tempfile.TemporaryDirectory() as folder:
        batch = Path(folder, "run-7.jsonl")
        batch.write_bytes(b'{"hash": "b2", "answers": {}, "tokens": 2}\n{"hash": "a1", "answers": {}, "tokens": 1}\n')
        eval_sets.pack(Path(folder))
        batch.write_bytes(b'{"hash": "c3", "answers": {}, "tokens": 3}\n')
        eval_sets.pack(Path(folder))
        packed = gzip.decompress(Path(folder, "run-7.jsonl.gz").read_bytes()).decode("utf-8").splitlines()
        assert [line[10:12] for line in packed] == ["a1", "b2", "c3"] and not batch.exists()
        store = eval_sets.CallStore(Path(folder))
        assert store.get("c3") == {"answers": {}, "tokens": 3} and store.get("a1") is not None


def test_the_dev_replay_runs_from_a_clean_clone() -> None:
    """The dev replay's reference and the Decisions answers it reads are committed (regress/sets): each set's reference
    holds every one of its questions once, a served label each, and the recorded answers hold every call the reference
    made. This checks Decision coverage for 1,757 dev questions and 91 demo questions. Full replay also requires
    the source datasets and text vectors."""
    from regress import eval_sets
    from regress.run_dev_decisions import SETS, reference
    sizes = {"messy": 120, "wtq": 300, "databench": 300, "freshdev": 622, "tabs": 134, "dated": 343, "demo": 91}
    store = eval_sets.CallStore()
    for name in SETS:
        held = reference(name)
        assert len(held) == sizes[name], (name, len(held))
        assert all(row["label"] in ("right", "flagged_right", "flagged_wrong", "wrong", "asked") for row in held.values()), name
        missing = [digest for row in held.values() for digest in row.get("calls") or [] if store.get(digest) is None]
        assert not missing, f"{name}: {len(missing)} calls of the reference are not recorded"


def test_a_sources_similarity_is_read_on_bge_m3s_scale() -> None:
    """The decoder's cuts were set on stock bge-m3's cosines, and Gemini Embedding 2 holds texts closer: on its raw
    cosines Option 1 listed readings with filters the question never asked for ("visits per department" read "where No
    Show is N", 2026-12-13). The stock reading adds each target's similarity on bge-m3's scale (the source's ``scaled``,
    the bundle's quantile map). Contrast: a map fitted for another source, or one whose points do not rise, is refused."""
    import json
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / stock.STOCK_SCALE
        path.write_text(json.dumps({"source": "gemini-embedding-2/768", "onto": "bge-m3",
                                    "points": [[0.4, 0.1], [0.8, 0.5], [1.0, 1.0]]}), encoding="utf-8")
        xs, ys = stock.read_scale(path, "gemini-embedding-2/768")
        assert np.allclose(np.interp([0.4, 0.6, 0.9, 1.0], xs, ys), [0.1, 0.3, 0.75, 1.0])
        for bad, name in (({"source": "other/12", "onto": "bge-m3", "points": [[0, 0], [1, 1]]}, "gemini-embedding-2/768"),
                          ({"source": "gemini-embedding-2/768", "onto": "bge-m3", "points": [[0.5, 0], [0.5, 1]]}, "gemini-embedding-2/768")):
            path.write_text(json.dumps(bad), encoding="utf-8")
            try:
                stock.read_scale(path, name)
            except RuntimeError:
                pass
            else:
                raise AssertionError(f"a scale was read: {bad}")

    class Halved(FakeBackbone):
        def scaled(self, similarity):
            return similarity / 2

    from engine.program.answer import prepare_catalog
    from engine.program.words import read_question
    _use_fake_reader()
    catalog = _catalog()
    prepared = prepare_catalog(catalog)
    plain = stock.StockReader(FakeBackbone()).read("total amount in the East", catalog, prepared.decoder, prepared.targets)
    halved = stock.StockReader(Halved()).read("total amount in the East", catalog, prepared.decoder, prepared.targets)
    floor = read_question("total amount in the East", catalog, prepared.decoder).scores
    moved = [name for name in plain.reading.scores if plain.reading.scores[name] != floor.get(name, 0.0)]
    assert moved, "no target's similarity reached the reading"
    for name in moved:
        added = plain.reading.scores[name] - floor.get(name, 0.0)
        assert abs((halved.reading.scores[name] - floor.get(name, 0.0)) - added / 2) < 2e-4, name


def test_a_warmed_reader_owns_its_weights_and_reads_the_same() -> None:
    # 2026-11-25: an instance's first question spent about 8 s on each stock reading (24 and 37 s on its first request)
    # and later questions 0.2 s: the backbone's weights stay mapped from their file until first read. warm() copies
    # them into the process's own memory and encodes once at every length, into no cache, and reads nothing new.
    torch = _torch()

    class Backbone(torch.nn.Module):
        dim = 4

        def __init__(self):
            super().__init__()
            self.weight = torch.nn.Parameter(torch.arange(16, dtype=torch.float32).reshape(4, 4) / 16)
            self.register_buffer("offset", torch.ones(4))
            self.lengths = []

        def encode_texts(self, texts, *, max_tokens=32, batch=32):
            distinct = sorted(set(texts), key=lambda text: (len(text), text))
            self.lengths.extend(len(text.split()) for text in distinct)
            rows = [torch.tensor([float(len(text)), float(sum(map(ord, text)) % 7), 1.0, 0.0]) for text in distinct]
            return distinct, (torch.stack(rows) @ self.weight + self.offset) if rows else torch.zeros((0, self.dim))

        def text_tokens(self, texts, *, max_tokens=32):
            return [len(text.split()) + 2 for text in texts]

    backbone = Backbone()
    reader = stock.StockReader(stock.BackboneVectors(backbone))
    before = reader.encode(["total amount", "Paris"])
    reader.cache.clear()
    storages = (backbone.weight.data_ptr(), backbone.offset.data_ptr())
    assert reader.warm() is reader
    assert backbone.weight.data_ptr() != storages[0], "the weights were not copied"
    assert backbone.offset.data_ptr() != storages[1], "the buffers were not copied"
    assert set(backbone.lengths) >= set(range(1, stock.TEXT_TOKENS + 1)), "a token length was never encoded"
    assert not reader.cache, "warming wrote the cache"
    assert torch.allclose(torch.from_numpy(reader.encode(["total amount", "Paris"])), torch.from_numpy(before)), "warming changed a reading"


def test_a_questions_encoding_runs_before_a_background_encoding() -> None:
    """A question's six texts waited 49.6 s behind an upload's encoding on one instance (2026-12-04): the stock reader
    held one lock through every forward pass, in arrival order. On the model worker a question's job runs as soon as
    the job running when it arrives ends; a background encoding's later chunks wait. Contrast: two background
    encodings run in the order they came."""
    import threading
    from engine.compute import background

    started, release, order = threading.Event(), threading.Event(), []

    class Slow(FakeBackbone):
        def encode_texts(self, texts, *, max_tokens=32, batch=32):
            order.append(texts[0].split()[0])
            if len(order) == 1:
                started.set()
                release.wait(10)
            return super().encode_texts(texts, max_tokens=max_tokens, batch=batch)

    reader = stock.StockReader(Slow())

    def upload():
        with background():
            reader.encode([f"upload {i}" for i in range(3 * stock.KEEP_CHUNK)])

    thread = threading.Thread(target=upload)
    thread.start()
    assert started.wait(10), "the upload's first chunk began"
    asking = threading.Thread(target=lambda: reader.encode(["question total sales", "question east"]))
    asking.start()
    deadline = time.time() + 10
    while time.time() < deadline and len(reader._flight) < 3 * stock.KEEP_CHUNK + 2:
        time.sleep(0.01)
    release.set()
    asking.join(10)
    thread.join(10)
    assert order == ["upload", "question", "upload", "upload"], order
    assert len(reader.cache) == 3 * stock.KEEP_CHUNK + 2


def test_a_questions_texts_never_wait_behind_a_background_encoding_on_the_endpoint() -> None:
    """On the endpoint (Gemini Embedding 2, a remote source) every chunk went to one first-in-first-out pool of
    REMOTE_CHUNKS, so a question asked while an upload's vectors were being read queued behind its chunks: the local
    path's priority (test_a_questions_encoding_runs_before_a_background_encoding) did not hold. A question's own texts
    are sent from its own thread on the endpoint's urgent lane, and a background chunk not yet sent that holds a text it
    needs is taken back and sent with them; a chunk already being sent is waited on, never sent twice."""
    import threading
    from engine.compute import background

    release, calls, lock = threading.Event(), [], threading.Lock()

    class Endpoint(FakeBackbone):
        local = False

        def encode(self, texts, *, urgent=False):
            with lock:
                calls.append((urgent, texts[0].split()[0], len(texts)))
            if not urgent:
                release.wait(10)
            return super().encode(texts)

    reader = stock.StockReader(Endpoint())
    chunks = [[f"up{at} {i}" for i in range(stock.KEEP_CHUNK)] for at in range(stock.REMOTE_CHUNKS + 2)]

    def upload():
        with background():
            reader.encode([text for chunk in chunks for text in chunk])

    thread = threading.Thread(target=upload)
    thread.start()
    deadline = time.time() + 10
    while time.time() < deadline and len(calls) < stock.REMOTE_CHUNKS:
        time.sleep(0.01)
    assert len(calls) == stock.REMOTE_CHUNKS and not release.is_set(), calls
    queued = chunks[-1][0]                          # a background chunk not yet sent
    asked = reader.encode(["question total sales", "question east", queued])
    assert asked.shape == (3, FakeBackbone.dim) and not release.is_set(), "answered while the background calls are held"
    urgent = [call for call in calls if call[0]]
    assert urgent == [(True, "question", 2 + stock.KEEP_CHUNK)], urgent
    release.set()
    thread.join(10)
    assert not thread.is_alive()
    sent = sorted(name for _urgent, name, _n in calls if name.startswith("up"))
    assert sent == sorted(f"up{at}" for at in range(stock.REMOTE_CHUNKS + 1)), "each chunk sent once"
    assert len(reader.cache) == (stock.REMOTE_CHUNKS + 2) * stock.KEEP_CHUNK + 2


def test_every_embedding_call_sees_the_requests_deadline() -> None:
    """The request's deadline is a ContextVar (engine/request_deadline), which a pool's thread does not inherit: the
    embedding pool's calls and the stock reading's background chunks ran with no deadline, so a stalled call ran to its
    own timeout past the request's (the 2026-12-15 review). Each call now runs in its caller's context."""
    import threading
    from engine import config as engine_config
    from engine import llm, request_deadline
    from engine.compute import background

    seen, lock = [], threading.Lock()

    def transport(texts):
        with lock:
            seen.append(request_deadline.remaining())
        return np.ones((len(texts), engine_config.VECTORS_DIMENSIONS), dtype=np.float32)

    held = llm.EMBED_TRANSPORT
    llm.EMBED_TRANSPORT = transport
    token = request_deadline.begin(5)
    try:
        llm.embed([f"cell {at}" for at in range(4 * llm.EMBED_TEXTS)])
        assert len(seen) == 4 and all(left is not None and 0 < left <= 5 for left in seen), seen
        seen.clear()

        class Endpoint(FakeBackbone):
            local = False

            def encode(self, texts, *, urgent=False):
                with lock:
                    seen.append(request_deadline.remaining())
                return super().encode(texts)

        with background():
            stock.StockReader(Endpoint()).encode([f"up{at} {i}" for at in range(4) for i in range(stock.KEEP_CHUNK)])
        assert len(seen) == 4 and all(left is not None and 0 < left <= 5 for left in seen), seen
    finally:
        request_deadline.end(token)
        llm.EMBED_TRANSPORT = held


def test_every_embedding_call_waits_for_its_lanes_bound() -> None:
    """A lone call (one text, or texts that fit one call) ran in its caller's thread, past its lane's bound: twelve
    questions' one-text calls were twelve in flight at an urgent bound of eight (the 2026-12-15 review). Every call,
    lone or one of several, now runs on its lane's pool: in each lane, lone calls and batches together never pass the
    lane's bound. A call whose request's time ran out while it was queued is not sent; when one call of a request fails,
    its calls still queued are not sent. Here beside the engine's other embedding tests: llm.embed reads numpy, which the
    chat image, whose build runs tests.test_llm, does not install (chat build 2f399712, 2026-12-16)."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import patch

    from engine import config, request_deadline

    width = config.VECTORS_DIMENSIONS
    for urgent, bound in ((True, llm.EMBED_URGENT_CONCURRENT), (False, llm.EMBED_CONCURRENT)):
        for many in (1, 3 * llm.EMBED_TEXTS):     # a lone call each, and several calls each
            lock, active, peak = threading.Lock(), [0], [0]

            def held(texts):
                with lock:
                    active[0] += 1
                    peak[0] = max(peak[0], active[0])
                time.sleep(0.05)
                with lock:
                    active[0] -= 1
                return np.ones((len(texts), width), np.float32)

            with patch.object(llm, "EMBED_TRANSPORT", held), ThreadPoolExecutor(max_workers=3 * bound) as callers:
                list(callers.map(lambda i: llm.embed([f"{i} {t}" for t in range(many)], urgent=urgent), range(3 * bound)))
            assert 1 < peak[0] <= bound, (urgent, many, peak[0], bound)
    # a call queued past its request's time is not sent
    sent = []
    gate = threading.Event()

    def slow(texts):
        sent.append(len(texts))
        gate.wait(2)
        return np.ones((len(texts), width), np.float32)

    with patch.object(llm, "EMBED_TRANSPORT", slow), ThreadPoolExecutor(max_workers=llm.EMBED_URGENT_CONCURRENT) as callers:
        blockers = [callers.submit(llm.embed, [f"block {i}"], urgent=True) for i in range(llm.EMBED_URGENT_CONCURRENT)]
        while len(sent) < llm.EMBED_URGENT_CONCURRENT:
            time.sleep(0.01)
        token = request_deadline.begin(0.05)
        try:
            late = llm._embed_pool(True).submit(llm.contextvars.copy_context().run, llm._embed_call, ["late"])
            time.sleep(0.1)
        finally:
            request_deadline.end(token)
        gate.set()
        for blocker in blockers:
            blocker.result()
        try:
            late.result()
        except request_deadline.RequestTimedOut:
            pass
        else:
            raise AssertionError("a call queued past its request's time was sent")
    assert len(sent) == llm.EMBED_URGENT_CONCURRENT, sent
    # one call fails: the request's calls still queued are cancelled, never sent
    sent.clear()

    def failing(texts):
        sent.append(len(texts))
        time.sleep(0.05)
        raise llm.LLMUnavailable("down")

    with patch.object(llm, "EMBED_TRANSPORT", failing):
        try:
            llm.embed([f"text {t}" for t in range(40 * llm.EMBED_TEXTS)])
        except llm.LLMUnavailable:
            pass
        else:
            raise AssertionError("a failed call's request returned vectors")
    time.sleep(0.3)
    assert len(sent) < 40, f"{len(sent)} of 40 calls sent after the first failed"
    print("  PASS  every embedding call waits for its lane's bound; an expired or abandoned call is not sent")


def test_a_questions_texts_go_to_the_endpoint_as_small_calls_at_once() -> None:
    """A call's time grows with its texts, so a question's own texts (engine/llm.py embed(urgent=True)) are spread over
    the urgent lane's calls, EMBED_URGENT_TEXTS at least and EMBED_TEXTS at most a call, and come back in their order;
    a background encoding keeps calls of EMBED_TEXTS."""
    from engine import config as engine_config
    from engine import llm

    sent = []

    def transport(texts):
        sent.append(len(texts))
        return np.asarray([[float(len(text)), 1.0] + [0.0] * (engine_config.VECTORS_DIMENSIONS - 2) for text in texts], dtype=np.float32)

    held = llm.EMBED_TRANSPORT
    llm.EMBED_TRANSPORT = transport
    try:
        texts = [f"phrase {'x' * at}" for at in range(34)]
        vectors = llm.embed(texts, urgent=True)
        assert sorted(sent) == sorted([llm.EMBED_URGENT_TEXTS] * 3 + [34 - 3 * llm.EMBED_URGENT_TEXTS]), sent
        expected = np.asarray([[float(len(text)), 1.0] for text in texts])
        expected /= np.linalg.norm(expected, axis=1, keepdims=True)
        assert np.allclose(vectors[:, :2], expected), "rows in the texts' order"
        sent.clear()
        llm.embed([f"cell {at}" for at in range(1000)], urgent=True)
        assert sent == [llm.EMBED_TEXTS] * 20, "a question's large read: calls of EMBED_TEXTS at most"
        sent.clear()
        llm.embed(texts)
        assert sent == [34], "a background encoding: calls of EMBED_TEXTS"
    finally:
        llm.EMBED_TRANSPORT = held


def test_the_model_worker_runs_on_the_threads_its_process_set() -> None:
    """The worker set torch's thread count to the machine's CPUs when it started, over the count its process had set:
    the keep gate's three set processes (--threads 6 each) took a 32-CPU build machine's 32 apiece and ran ten times
    slower (2026-12-11). The count is the entry point's (engine/server.py main: the instance's quota); the worker reads
    with it and leaves it as it was."""
    torch = _torch()
    from engine.compute import ModelWorker
    held = torch.get_num_threads()
    try:
        torch.set_num_threads(2)
        worker = ModelWorker()
        inside = worker.run(torch.get_num_threads)
        assert inside == 2, f"the worker read on {inside} threads where its process set 2"
        assert torch.get_num_threads() == 2, "the process's count changed"
    finally:
        torch.set_num_threads(held)
    print("PASS: the model worker runs on the threads its process set")


def test_a_question_waiting_on_texts_in_flight_raises_their_job() -> None:
    """Texts a background job is still to encode are not encoded twice: a question that needs them waits on that job,
    raised to the question's priority, so it runs before the background jobs queued ahead of it."""
    import threading
    from engine.compute import background

    started, release, order = threading.Event(), threading.Event(), []

    class Slow(FakeBackbone):
        def encode_texts(self, texts, *, max_tokens=32, batch=32):
            order.append(texts[0].split()[0])
            if len(order) == 1:
                started.set()
                release.wait(10)
            return super().encode_texts(texts, max_tokens=max_tokens, batch=batch)

    reader = stock.StockReader(Slow())
    first = [f"aaa {i}" for i in range(stock.KEEP_CHUNK)]
    second = [f"bbb {i}" for i in range(stock.KEEP_CHUNK)]
    third = [f"ccc {i}" for i in range(stock.KEEP_CHUNK)]

    def upload():
        with background():
            reader.encode(first + second + third)

    thread = threading.Thread(target=upload)
    thread.start()
    assert started.wait(10)
    asking = threading.Thread(target=lambda: reader.encode([third[0]]))
    asking.start()
    time.sleep(0.2)
    release.set()
    asking.join(10)
    thread.join(10)
    assert order == ["aaa", "ccc", "bbb"], order


def test_a_texts_vector_is_computed_at_one_shape_whatever_is_read_beside_it() -> None:
    """Padded to the longest text of its batch, a text got other float noise, so a run's order moved the closed
    questions' bodies (3 of 1,433 dev answers with no change made, 2026-12-06). Every text is padded to its length's
    bucket; a batch holds only the texts it reads, since its row count changes no vector and its cost is linear in its
    rows (a question's 6 texts read as 64 rows took 9.8 s where 6 took 1.1 s). Measured on bge-m3 itself: bit-identical
    alone, among 6 and among 73."""
    torch = _torch()
    from engine.named.backbone import TextBackbone, bucket_of

    shapes = []

    class Tokenizer:
        pad_token_id = 1

        def __call__(self, texts, truncation=True, max_length=32):
            return {"input_ids": [[2] + [5 + len(word) for word in text.split()][:max_length - 2] + [3] for text in texts]}

    class Encoder(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.config = type("Config", (), {"hidden_size": 3})()
            self.weight = torch.nn.Parameter(torch.ones(1))

        def forward(self, input_ids, attention_mask):
            shapes.append(tuple(input_ids.shape))
            hidden = torch.stack([input_ids.float(), input_ids.float() ** 2, attention_mask.float()], dim=-1)
            return type("Out", (), {"last_hidden_state": hidden})()

    backbone = TextBackbone(Encoder(), Tokenizer())
    alone = backbone.encode_texts(["total sales"], max_tokens=32, batch=4)
    beside = backbone.encode_texts(["a", "total sales", "a much longer text of many words read here", "b c"], max_tokens=32, batch=4)
    assert torch.equal(alone[1][0], beside[1][beside[0].index("total sales")])
    assert shapes[0] == (1, 8), "one text is one row at its bucket's length"
    assert all(length in (8, 16, 32) and rows <= 4 for rows, length in shapes), shapes
    assert [bucket_of(n, 32) for n in (1, 8, 9, 16, 17, 40)] == [8, 8, 16, 16, 32, 32]


SALES = [["Order", "City", "Placed", "Amount"], ["o1", "York", "2024-02-03", 900000.0], ["o2", "Leeds", "2024-02-17", 1200000.0], ["o3", "York", "2024-03-05", 300000.0],
         ["o4", "Leeds", "2024-03-21", 0.0], ["o5", "York", "2024-04-02", 2500000.0], ["o6", "Hull", "2024-04-19", ""], ["o7", "York", "2024-04-28", 40000.0], ["o8", "Hull", "2024-05-11", 650000.0]]


def test_a_month_written_without_its_year_is_read_beside_the_reading_call() -> None:
    """The outside review of 2026-12-24: how a question restricts a date was asked only where it writes a year, so "how many
    orders were placed before april" counted April's (3 for 4). A call of its own beside the reading call, of the question
    alone, asks it where some date column's days lie in one year (closed.written_record); its answers join the late and
    the kinds lists alone. The reading call's body is the one it was: worded into it, the same questions moved the lists of
    338 of 446 dev questions, most naming no month. Negative: a sheet whose one date column holds two years asks nothing
    about dates, nor does a question that writes its year."""
    from engine.program.closed import sheet_years, written_record
    yes = lambda option: (lambda question: {option: 0.9, NONE: 0.05})     # noqa: E731
    wanted = {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Placed", "stated_period": "month 04"}
    said, listed, transport = _all_listed("how many orders were placed before april", SALES, _counting_rule(wanted, {"date_relation": yes("before")}), name="Orders")
    before = [rows[0][0] for line, rows in listed.items() if line.startswith("the number of lines on") and line.endswith("2024-03-31")]
    assert before == [4], [line for line in listed][:8]
    reading = next(body for body in transport.bodies if "form" in body["questions"])
    assert "date_relation" not in reading["questions"] and "written_blank" not in reading["questions"], "the reading call asks what it asked"
    always, dates = {"written_blank", "written_magnitude", "magnitude_alone"}, {"run_first", "run_last", "period_count", "date_relation"}
    asked = written_record("how many orders were placed before april", {}, _catalog(SALES))
    assert asked.state == {"question": "how many orders were placed before april"} and asked.years == ("2024",) and set(asked.questions) == always | dates
    two_years = [*SALES, ["o9", "York", "2023-04-02", 1.0]]
    for question, scores, rows in (("how many orders were placed before april", {}, two_years), ("before april 2024", {"period:2024": 1.0}, SALES)):
        asked = written_record(question, scores, _catalog(rows))
        assert set(asked.questions) == always and not asked.years, (question, sorted(asked.questions))
    assert "written_day" in written_record("how many orders after march 15", {}, _catalog(SALES)).questions
    # a column of birth dates beside it, and a word among the days ("pending"), leave the orders their one year
    beside = [[*SALES[0], "Born"], *([*row, f"{1950 + 4 * at}-07-0{at + 1}"] for at, row in enumerate(SALES[1:]))]
    pending = [*SALES, ["o9", "York", "pending", 1.0]]
    assert sheet_years(_catalog(beside)) == ("2024",) == sheet_years(_catalog(pending)) and sheet_years(_catalog(two_years)) == ()
    # a day number is a day of each month that has it
    asked = written_record("how many orders were placed after feb 29", {}, _catalog(SALES))
    assert "2024-02-29" in asked.days.values()


# each sum of its amounts is of one set of its days alone
TAKINGS = [["Day", "Till", "Amount"], ["2025-03-05", "ash", 10.0], ["2025-03-15", "bay", 20.0], ["2025-05-03", "ash", 40.0], ["2025-05-20", "bay", 80.0], ["2025-06-01", "ash", 160.0],
           ["2025-06-02", "bay", 320.0], ["2025-08-10", "ash", 640.0], ["2025-08-11", "bay", 1280.0]]


def test_a_day_written_without_its_year_is_a_day_of_the_sheets_year() -> None:
    """"Total sales from March 9 to June 2" added up the sales of those two days alone, since the days a question names
    without a year share one choice and each fell below none, and "between 3/5 and 6/15" named no day (made-up sheets,
    2026-12-25). Where the dates lie in one year the written call offers each day the question may name, in words or in
    digits: "3/5" both ways round unless a number above twelve or the sheets' own cells tell the order, "5.3." the day
    first. Two days named are the ends, whatever months they lie in. Contrastive: "in March" is the month and "from March
    to May" whole months, beside a count too, and a day written with its year is read without the call. Negative: dates
    that lie in two years are asked of nothing, a decimal, a score and a time are no day, and a day held at less than
    DAY_SHARE is not named."""
    from engine.program.closed import DAYS_NAMED_QUESTION, written_record
    book = _catalog(TAKINGS, name="Tills")
    offered = lambda question, catalog=book: list(written_record(question, {}, catalog).days.values())     # noqa: E731
    assert offered("total sales since June 2") == [f"2025-{month:02d}-02" for month in range(1, 13)]
    asked = written_record("total sales since June 2", {}, book).questions["written_day"]
    assert asked["instructions"] == DAYS_NAMED_QUESTION and asked["criteria"][NONE] == "no day is named"
    assert {"2025-03-15", "2025-08-10"} <= set(offered("total sales from 15 March to 10 August"))
    in_words = _catalog([["Day", "Amount"], ["15/03/2025", 10.0], ["20/05/2025", 20.0], ["02/06/2025", 40.0], ["11/08/2025", 80.0]])
    assert in_words.day_first and book.day_first is None
    for question, days in (("total sales on 3/5", ["2025-03-05", "2025-05-03"]), ("total sales on 5.3.", ["2025-03-05"]), ("total sales on 3/15", ["2025-03-15"]), ("total sales on 15/3", ["2025-03-15"]),
                           ("total sales between 3/5 and 6/15", ["2025-03-05", "2025-06-15"]), ("total sales between 5/3 and 15/6", ["2025-03-05", "2025-06-15"]),
                           ("sales of the 5.3. and the 6.4.", ["2025-03-05", "2025-04-06"]), ("total sales on 14/15", []), ("total sales on 2/30", []), ("how many took 3.5 hours", []),
                           ("how many ended 3-2", []), ("how many were rung up at 12:30", []), ("total sales in March", [])):
        assert offered(question) == days, (question, offered(question))
    assert offered("total sales on 3/5", in_words) == ["2025-05-03"], offered("total sales on 3/5", in_words)
    assert {"2026-02-11"} == {day for day in offered("total sales since February 11", _catalog(APRIL_TO_MARCH)) if day[5:7] == "02"}, "a day of the year the sheet keeps"

    def holds(field, *parts, none=0.05):
        """One question of the written call answered with the options that hold each part, at its share."""
        return {field: lambda asked: {**{_option(asked, part): share for part, share in parts}, NONE: none}}
    total = {"form": "agg", "aggregate": "sum", "answer_type": "sum", "filter": "Day", "measure": "Amount"}
    march, whole = {**total, "stated_period": "month 03"}, 'the total of Amount on "Tills"'

    def read(question, wanted, more):
        """The first line of the last list that keeps some days, and its figure; and the written calls made."""
        _said, listed, transport = _all_listed(question, TAKINGS, _counting_rule(wanted, more), name="Tills")
        return next(((line, rows[0][0]) for line, rows in listed.items() if line.startswith(f"{whole} where Day ") and " and " not in line), None), [body["questions"] for body in transport.bodies if "written_blank" in body["questions"]]
    for question, more, days, figure in (
            ("total sales since June 2", {**holds("written_day", ("2025-06-02", 0.9)), **holds("date_relation", ("from", 0.9))}, "2025-06-02..9999-12-31", 2240.0),
            ("total sales from 15 March to 10 August", {**holds("written_day", ("2025-03-15", 0.45), ("2025-08-10", 0.45)), **holds("date_relation", ("between", 0.9)), **holds("run_first", ("2025-03", 0.9)),
                                                        **holds("run_last", ("2025-08", 0.9))}, "2025-03-15..2025-08-10", 1260.0),
            ("total sales on 3/5", {**holds("written_day", ("2025-03-05", 0.9)), **holds("date_relation", ("on", 0.9))}, "2025-03-05", 10.0),
            ("total sales on 3/5", {**holds("written_day", ("2025-05-03", 0.9)), **holds("date_relation", ("on", 0.9))}, "2025-05-03", 40.0),
            ("total sales up to 5.3.", {**holds("written_day", ("2025-03-05", 0.9)), **holds("date_relation", ("until", 0.9))}, "0001-01-01..2025-03-05", 10.0),
            ("sales of March 5 and June 2", {**holds("written_day", ("2025-03-05", 0.42), ("2025-06-02", 0.42), ("2025-03-02", 0.09), none=0.01), **holds("date_relation", ("on", 0.9))}, "2025-03-05 or 2025-06-02", 330.0)):
        line, _asked = read(question, total, more)
        assert line == (f"{whole} where Day {_days_in_words(days)}", figure), (question, line)
    # a month, whole months, and a day written with its year
    line, [asked] = read("total sales in March", march, holds("date_relation", ("on", 0.9)))
    assert line == (f"{whole} where Day falls in March", 30.0) and "written_day" not in asked, line
    line, [asked] = read("total sales of the top 3 tills in March", march, holds("date_relation", ("on", 0.9)))
    assert line == (f"{whole} where Day falls in March", 30.0) and "written_day" in asked, line
    line, [asked] = read("total sales from March to May", total, {**holds("date_relation", ("between", 0.9)), **holds("run_first", ("2025-03", 0.9)), **holds("run_last", ("2025-05", 0.9))})
    assert line == (f"{whole} where Day falls in 2025-03-01..2025-05-31", 150.0) and "written_day" not in asked, line
    line, [asked] = read("total sales on 2025-06-02", total, {})
    assert line == (f"{whole} where Day falls in 2025-06-02", 320.0) and not {"written_day", "date_relation", "run_first"} & set(asked), (line, sorted(asked))
    asked = written_record("total sales since June 2", {}, _catalog([*TAKINGS, ["2023-04-02", "ash", 5.0]])).questions
    assert not {"written_day", "date_relation", "run_first"} & set(asked), sorted(asked)


def test_an_amount_is_read_at_the_magnitude_the_question_writes_it_in() -> None:
    """The outside review of 2026-12-24: "how many properties cost over a million" (Real, 26,026 of every line for 1,955) was
    read above 1, since the number question asks of a number written under a magnitude and "a million" writes none; and one
    choice for the whole question read "between 400k and 1 million" as 1,000 to 400,000 (1 for 6). The written call asks
    which magnitudes the question writes, whether one stands alone, and of each number, where it writes two, its own.
    Negative: a count beside an amount keeps its digits, and a question that writes no magnitude adds nothing."""
    from engine.program.closed import magnitude_scores, written_record
    yes = lambda option: (lambda question: {option: 0.9, NONE: 0.05})     # noqa: E731
    lines = lambda listed: {line.rpartition(" where ")[2]: rows[0][0] for line, rows in listed.items() if line.startswith("the number of lines on") and " where " in line}     # noqa: E731
    counted = {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Amount"}
    rule = _counting_rule({**counted, "comparison": ">", "stated_number": "1"}, {"written_magnitude": yes("g06"), "magnitude_alone": yes("alone"), **_compared({"word": OVER})})
    assert lines(_all_listed("how many orders were over a million", SALES, rule, name="Orders")[1]).get("Amount is above 1000000") == 2
    asked = written_record("how many orders were between 400k and 1 million", {"number:400": 1.0, "number:1": 1.0, "number:2024": 1.0}, _catalog(SALES))
    assert asked.amounts == {"magnitude_0": "1", "magnitude_1": "400"} and "its number 400 in" in asked.questions["magnitude_1"]["instructions"], asked.amounts
    assert not written_record("how many orders were over 400k", {"number:400": 1.0}, _catalog(SALES)).amounts, "one number is the question's one magnitude"
    # a cell that writes "number:" itself is no number the question states (Airbnb: "how many listings are there" had no answer)
    worded = {"value:t0.1=licence number: 09/869": 1.0, "number:3": 1.0, "number:50": 1.0}
    assert written_record("how many orders", worded, _catalog(SALES)).amounts == {"magnitude_0": "3", "magnitude_1": "50"}
    rule = _counting_rule({**counted, "comparison": "between"}, {"written_magnitude": yes("g06"), "magnitude_0": yes("g06"), "magnitude_1": yes("g03"), **_compared({"400": AN_END, "1": AN_END}), "number_range": lambda question: {next(option for option in question["criteria"] if option != NONE): 0.9, NONE: 0.05}})
    held = lines(_all_listed("how many orders were between 400k and 1 million", SALES, rule, name="Orders")[1])
    assert held.get("Amount is between 400000 and 1000000") == 2 and not any("between 1000 and 400000" in line for line in held), held
    held = lines(_all_listed("how many orders are there", SALES, _counting_rule({"form": "agg", "aggregate": "count", "answer_type": "count"}), name="Orders")[1])
    assert not any("1000000" in line for line in held), held
    # a table whose unit one header states ("Valuation ($bn)") can hold a column in full beside it: a late reading keeps both sizes
    sized = lambda late: {name for name in magnitude_scores({"number:2": 1.0}, {"g06": 0.9, NONE: 0.05}, (9,), late) if name.startswith("number:")}     # noqa: E731
    assert sized(True) == {"number:2", "number:2000000", "number:0.002"} and sized(False) == {"number:2", "number:0.002"}, (sized(True), sized(False))


DUES = [["Client", "Owed"], ["Asha", 45000.0], ["Bala", 120000.0], ["Chitra", 640000.0], ["Dev", 980000.0], ["Esha", 1320000.0], ["Firoz", 1900000.0], ["Gita", 7800000.0], ["Hari", 12500000.0], ["Indu", 900.0]]


def test_each_end_of_a_range_is_at_the_size_it_is_written_in() -> None:
    """"How many clients owe between 1 lakh and 10 lakh" was counted from 10 to 1,000,000 (made-up dues, 2026-12-26): every
    number a whole power of ten from another passed for its size, so the 100,000 of 1 lakh went to the 10. A late reading
    says which number each size was made of (sized:<size>=<number>), and the range runs from 100,000 to 1,000,000. "1 lakh
    and 1 crore" is one number at two sizes, beside a count of three as well, and "1 lakh and 1.5 million" runs from
    100,000 though the call gives the 1 a tenth of a chance to be millions. Contrastive: "between 1 thousand and 2 million"
    is 1,000 to 2,000,000, and two amounts written in full are what they are, however round. Negative: no range runs from
    a number as written to another one's size, and the 2 of "which 2 clients" is no two lakh."""
    import re
    counted = {"form": "agg", "aggregate": "count", "answer_type": "count", "comparison": "between", "filter": "Owed"}
    ranked = {"form": "rank", "entity": "line", "direction": "highest", "measure": "Owed", "shown": "Client", "answer_type": "name", "comparison": "between", "filter": "Owed"}
    either = lambda one, other, share=0.5: (lambda _question: {one: share, other: 0.9 - share, NONE: 0.02})     # noqa: E731
    lakh, none, ends = _said_so("g05"), (lambda _question: {NONE: 0.95}), lambda *numbers: _compared(dict.fromkeys(numbers, AN_END))
    whole, top = 'the number of lines on "Dues"', 'Client of the {} lines with the highest Owed on "Dues"'
    for question, reads, says, low, high, line, rows in (
            ("how many clients owe between 1 lakh and 10 lakh", counted, {"written_magnitude": lakh, "magnitude_0": lakh, "magnitude_1": lakh, **ends("1", "10")}, 100000, 1000000, whole, ((3,),)),
            ("how many clients owe between 1 and 10 lakh", counted, {"written_magnitude": lakh, "magnitude_0": lakh, "magnitude_1": lakh, **ends("1", "10")}, 100000, 1000000, whole, ((3,),)),
            ("how many clients owe between 1 lakh and 1 crore", counted, {"written_magnitude": either("g05", "g07"), **ends("1")}, 100000, 10000000, whole, ((6,),)),
            ("how many clients owe between 1 lakh and 100 lakh", counted, {"written_magnitude": lakh, "magnitude_0": lakh, "magnitude_1": lakh, **ends("1", "100")}, 100000, 10000000, whole, ((6,),)),
            ("which 3 clients owe the most between 1 lakh and 1 crore", ranked, {"written_magnitude": lakh, "magnitude_0": either("g05", "g07"), "magnitude_1": none, **_compared({"1": AN_END, "3": HOW_MANY})}, 100000, 10000000, top.format(3),
             (("Gita", 7800000.0), ("Firoz", 1900000.0), ("Esha", 1320000.0))),
            ("how many clients owe between 1 lakh and 1.5 million", counted, {"written_magnitude": either("g05", "g06"), "magnitude_0": either("g05", "g06", 0.78), "magnitude_1": _said_so("g06"), **ends("1", "1.5")}, 100000, 1500000, whole, ((4,),)),
            ("which 2 clients owe the most between 1 lakh and 10 lakh", ranked, {"written_magnitude": lakh, "magnitude_0": lakh, "magnitude_1": none, "magnitude_2": lakh, **_compared({"1": AN_END, "10": AN_END, "2": HOW_MANY})}, 100000, 1000000, top.format(2),
             (("Dev", 980000.0), ("Chitra", 640000.0))),
            ("how many clients owe between 1 thousand and 2 million", counted, {"written_magnitude": either("g03", "g06"), "number_magnitude": either("g03", "g06"), "magnitude_0": _said_so("g03"), "magnitude_1": _said_so("g06"), **ends("1", "2")}, 1000, 2000000, whole, ((6,),)),
            ("how many clients owe between 100 and 1000000", counted, ends("100", "1000000"), 100, 1000000, whole, ((5,),))):
        said, _listed, _transport = _all_listed(question, DUES, _counting_rule(reads, {"number_range": _said_so("b00"), **says}), name="Dues")
        assert (said.late_read_as[0], said.late_rows[0]) == (f"{line} where Owed is between {low} and {high}", rows), (question, said.late_read_as[:3], said.late_rows[:3])
        written = [float(number) for number in re.findall(r"\d+(?:\.\d+)?", question)]
        ranges = {tuple(map(float, found)) for other in _every_list(said) for found in re.findall(r"Owed is between ([\d.]+) and ([\d.]+)", other)} - {(low, high)}
        assert not [found for found in ranges if any(end in written for end in found) and not set(found) <= set(written)], (question, "an end as written beside another one's size", ranges)
        assert not any(re.search(r"\b(?:200000|300000)\b", other) for other in _every_list(said)), (question, "a count of lines is no amount")


def test_the_number_a_rate_is_per_is_read_beside_the_reading_call() -> None:
    """"How many registered nurses are there per 1,000 people" states how the ratio is given, and nothing to hold a figure
    against (the generated sweep, 2026-12-25: 0.0122 for 12.2). The written call asks it of a question that writes such
    a number in digits, so every other question's body is the one it was; the number read so is no amount on the late
    lists. Near it, a bound beside the rate stays a bound, a number written twice keeps its other place, and a question
    whose number is a bound alone keeps it."""
    from engine.program.closed import rate_scores, written_record
    asked = lambda question: written_record(question, {}, _catalog(SALES)).questions     # noqa: E731
    assert "rate_per" in asked("how many orders are there per 1,000 people") and "rate_per" in asked("orders per 100k people")
    assert "rate_per" not in asked("how many orders were over 1,500") and "rate_per" not in asked("the top 10 orders")
    held = {"number:1000": 2.0, "number:10": 2.0, "filter:t0.1": 1.0}
    read = {"p3": 0.9, NONE: 0.05}
    scores = rate_scores(held, "how many counties had 10 or more births per 1,000 people", read)
    assert scores.pop("rate_per:1000") > 0 and scores == {"number:10": 2.0, "filter:t0.1": 1.0}, scores
    assert "number:100" not in rate_scores({"number:100": 1.0}, "deaths per 100k people", {"p5": 0.9, NONE: 0.05})
    assert "number:1000" in rate_scores(held, "how many had over 1,000 deaths per 1,000 people", read)
    assert rate_scores(held, "how many orders were over 1,000", {"p3": 0.05, NONE: 0.9}) == held and rate_scores(held, "how many orders", None) == held


COUNTIES = [["County", "Cases per 100,000", "Residents"], ["Ash", 140.0, 52000.0], ["Birch", 95.0, 230000.0], ["Cedar", 101.0, 180000.0], ["Dell", 60.0, 99000.0], ["Elm", 320.0, 101000.0]]
NURSES = [["County", "Nurses", "People"], ["Ash", 30.0, 4000.0], ["Birch", 45.0, 6000.0], ["Cedar", 8.0, 2500.0], ["Dell", 21.0, 700.0]]


def test_a_bound_beside_the_number_a_rate_is_per_is_kept() -> None:
    """"How many counties have more than 100 cases per 100,000 residents" held nothing against 100: a hundred thousand is
    100 with a thousand after it too, so the 100 was spent as the number the rate is per and the 100,000 was left to bound
    a column (made-up counties, 2026-12-25). The number a rate is per is the one written as such, and only where none is
    the one a thousand or a million may stand after ("per 100 thousand"). Contrastive: "more than 100,000 residents"
    gives no rate and is held against 100,000 on the same sheet. Negative: the number a rate is per bounds nothing on the
    late lists, and one written twice keeps its other place."""
    from engine.program.closed import rate_scores
    for question, option, held, kept in (("more than 100 cases per 100,000 residents", "p5", (100, 100000), [100]), ("more than 5 deaths per 100 thousand residents", "p5", (5, 100), [5]),
                                         ("more than 1 nurse per 1,000 people", "p3", (1, 1000), [1]), ("more than 2 births per 1 million people", "p6", (1, 2), [2]),
                                         ("over 100 deaths per 100 residents", "p2", (100,), [100]), ("deaths per 1000 people", "p3", (1000,), [])):
        read = rate_scores({coordinate(SLOT_NUMBER, number): 2.0 for number in held}, question, {option: 0.9, NONE: 0.05})
        assert sorted(name for name in read if name.startswith("number:")) == [f"number:{number}" for number in kept], (question, read)
        assert sum(name.startswith("rate_per:") for name in read) == 1, (question, read)
    reads = {"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count"}
    rate = {"rate_per": lambda asked: {"p5": 0.9, NONE: 0.05}}
    said, listed, _transport = _all_listed("how many counties have more than 100 cases per 100,000 residents", COUNTIES, _counting_rule({**reads, "filter": "Cases"}, {**rate, **_compared({"100": OVER})}), name="Counties")
    assert listed.get('the number of lines on "Counties" where Cases per 100,000 is above 100') == ((3,),), list(listed)[:5]
    said, listed, _transport = _all_listed("how many counties have more than 100,000 residents", COUNTIES, _counting_rule({**reads, "filter": "Residents"}, _compared({"100000": OVER})), name="Counties")
    assert listed.get('the number of lines on "Counties" where Residents is above 100000') == ((3,),), list(listed)[:5]
    # what the number bounds on the late list, with the rate read and without it
    ratio = {"form": "calc", "calc_op": "/", "aggregate": "sum", "measure": [("Nurses", 0.45), ("People", 0.45)], "answer_type": "number", "filter": "County", "value": "County = 'Ash'"}
    ash = {**_values_named("County = 'Ash'"), **_compared({})}
    question = "how many nurses are there per 1,000 people in Ash"
    said, listed, _transport = _all_listed(question, NURSES, _counting_rule(ratio, {**ash, "rate_per": lambda asked: {"p3": 0.9, NONE: 0.05}}), name="Counties")
    assert ((7.5,),) in [listed[line] for line in listed if line.endswith(", per 1,000")], list(listed)[:5]
    assert not _held_against(said.late_read_as, "1000"), _held_against(said.late_read_as, "1000")[:5]
    said, listed, _transport = _all_listed(question, NURSES, _counting_rule(ratio, ash), name="Counties")
    assert _held_against(said.late_read_as, "1000") and not [line for line in listed if line.endswith(", per 1,000")], list(listed)[:5]


def test_a_loss_told_by_its_size_is_read_beside_the_reading_call() -> None:
    """"Which months of 2020 had a total trade deficit over $60 billion" kept every month, no balance being above 60, and "in
    how many of the cases is the hourly wage lower by a dollar or more" counted the differences at most 1 (the generated
    sweep, 2026-12-25). A call of its own asks whether an amount the question states is one the sheet holds with a minus
    sign, over the columns with figures on both sides of zero, each with lines of both: asked of the question alone,
    "payments out for more than $2,000" was held no such amount (0.09), and with the column's lines it is (0.99); one
    written in words ("half a percent") is asked of as well. The late lists then hold the bound below zero too, and the
    choice decides. Near it, a bound of such a column in a question that tells no loss is built as before, and a
    workbook with no figure below zero is not asked."""
    from engine.program.closed import signed_record, signed_scores
    ledger = [["Payee", "Note", "Amount"], ["Rent", "January", -1500.0], ["Client A", "deposit", 2400.0], ["Rent", "February", -2500.0], ["Fuel", "van", -61.5], ["Client B", "deposit", 310.0]]
    state, questions = signed_record("which payments out were over $2,000", {}, _catalog(ledger, name="Bank"))
    assert set(questions) == {"signed"} and set(questions["signed"]["criteria"]) == {"xc", NONE} and state["question"] == "which payments out were over $2,000"
    assert state["columns"] == {"c00": {"header": "Amount", "below zero": ["Rent, January: -1500", "Rent, February: -2500", "Fuel, van: -61.5"], "above zero": ["Client A, deposit: 2400", "Client B, deposit: 310"]}}, state
    assert signed_record("which fell by more than half a percent", {}, _catalog(COLD_DAYS))[1] and signed_record("how many orders were over 1,500", {}, _catalog(SALES)) == ({}, {})
    assert signed_scores({"number:5": 1.0}, {"xc": 0.4, NONE: 0.6}) == {"number:5": 1.0} == signed_scores({"number:5": 1.0}, None) and signed_scores({}, {"xc": 0.9, NONE: 0.1})["bounds:below"] > 0
    months = [["Month", "Exports", "Balance"], ["2024-01", 255.0, -67.0], ["2024-02", 262.0, -51.0], ["2024-03", 258.0, 12.0], ["2024-04", 263.0, -75.0]]
    told = {"signed": lambda question: {"xc": 0.95, NONE: 0.03}, **_compared({"60": OVER})}
    reads = {"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count", "filter": "Balance"}
    said, listed = _count_listed("how many months had a deficit over 60", months, _counting_rule(reads, told), name="Trade")
    assert said.late_asked and listed['the number of lines on "Trade" where Balance is below -60'] == 2, listed
    said, listed = _count_listed("how many months had a balance over 60", months, _counting_rule(reads, _compared({"60": OVER})), name="Trade")
    assert not any("below -60" in line for line in listed), listed


def test_three_periods_named_in_a_row_are_one_stretch() -> None:
    """"Total children apprehended for each of 2024, 2025 and 2026" was answered with 2024's alone: the reading names the three
    years, and a condition holds one period of a column (the generated sweep, 2026-12-25). Three or more years, quarters or
    months that follow one another are the stretch they make too, on the late lists. Near it nothing changes: two years
    are a stretch's ends or a contrast's sides, which other questions read, and three that do not follow one another make
    no stretch; a stretch the reading holds keeps its score."""
    from engine.program.closed import run_of_periods_scores
    years = {"period:2024": 1.0, "period:2025": 0.5, "period:2026": 0.9, "filter:t0.1": 2.0}
    assert run_of_periods_scores(years) == {**years, "period:2024-01-01..2026-12-31": 2.4}
    assert run_of_periods_scores({"period:2023-11": 1.0, "period:2023-12": 1.0, "period:2024-01": 1.0})["period:2023-11-01..2024-01-31"] == 3.0
    for held in ({"period:2024": 1.0, "period:2025": 1.0}, {"period:2021": 1.0, "period:2023": 1.0, "period:2024": 1.0}, {"period:2024": 1.0, "period:2025": -1.0, "period:2026": 1.0},
                 {**years, "period:2024-01-01..2026-12-31": 3.0}):
        assert run_of_periods_scores(held) == held, held
    sales = [["Order", "Placed", "Amount"], *([f"A{at}", f"{year}-0{month}-11", 10.0 * at] for at, (year, month) in enumerate(((2021, 1), (2022, 2), (2022, 5), (2023, 3), (2024, 4), (2024, 6)), start=1))]
    reads = {"form": "breakdown", "aggregate": "sum", "answer_type": "number", "measure": "Amount", "key": "Placed", "filter": "Placed", "grain": "year"}
    _said, listed, _transport = _all_listed("total amount for each of 2021, 2022 and 2023", sales, _counting_rule(reads), name="Orders")
    assert ((2021, 10.0), (2022, 50.0), (2023, 40.0)) in [tuple(tuple(row) for row in rows) for line, rows in listed.items() if "2021-01-01..2023-12-31" in line], list(listed)[:4]


def test_an_amount_of_zero_is_read_beside_a_blank() -> None:
    """The outside review of 2026-12-24 (Climate, "how many days had no sunshine at all"): 8,243 days whose hours of sun are
    blank were counted for the 1,894 whose hours are 0. The late lists hold both, and the choice reads which is asked.
    Negative: a question that asks for no blank lists neither first."""
    yes = lambda option: (lambda question: {option: 0.9, NONE: 0.05})     # noqa: E731
    counted = {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Amount"}
    _said, listed, _transport = _all_listed("how many orders have no amount at all", SALES, _counting_rule(counted, {"written_blank": yes("xb")}), name="Orders")
    held = {line.rpartition(" where ")[2]: rows[0][0] for line, rows in listed.items() if line.startswith("the number of lines on")}
    assert held.get("Amount is blank") == 1 and held.get("Amount is equal to 0") == 1, held
    _said, listed, _transport = _all_listed("how many orders are there", SALES, _counting_rule({"form": "agg", "aggregate": "count", "answer_type": "count"}), name="Orders")
    assert not any("is blank" in line or "equal to 0" in line for line in list(listed)[:3]), list(listed)[:4]


def test_the_division_asked_for_is_the_one_the_question_words() -> None:
    """The outside review of 2026-12-24 (Titanic): "how many times 5 is 20" is 4, so "how many times the average age of female
    is the average age of male" is the men's over the women's, 1.09, and 0.91 was served with no warning, as on 9 of 16
    questions so worded. Where a list offers a division and the same one turned round, one closed question beside the
    choice asks which of the two lines the question means (closed.twins_record), and the pair's probability is split by
    its odds. Negative: a list without the pair asks nothing, and an answer of neither leaves the choice as it was; the
    highest group's figure over the lowest's stands one way alone (group_gap), and a list that offered it raised."""
    from engine.program.closed import settled_as_asked, twins_record
    from engine.program.language import Agg, Calc, Col
    from engine.program.names import AVG, OVER
    from engine.program.language import Equals, Rank
    from engine.program.names import ENTITY_GROUP, HIGHEST, LOWEST
    age = Col("t0", 1); women, men = (Agg(AVG, age, "t0", (Equals(Col("t0", 0), who),)) for who in ("female", "male"))
    over, turned, plain = Calc(women, OVER, men), Calc(men, OVER, women), women
    lines = ["the women's over the men's", "the women's", "the men's over the women's"]
    state, questions, pairs = twins_record("how many times the average age of female is the average age of male", [((plain,), ("the women's",)), ((over, plain, turned), lines)])
    pair = pairs["division"]
    assert pair == ((over, turned),) and state == {"question": "how many times the average age of female is the average age of male"}
    assert questions["division"]["criteria"] == {"qa": lines[0], "qb": lines[2], NONE: "neither"}
    assert twins_record("how many", [((plain, over), lines[:2])]) == ({}, {}, {})
    highest, lowest = (Rank(ENTITY_GROUP, "t0", end, measure=age, function=AVG, key=Col("t0", 0), figure=True) for end in (HIGHEST, LOWEST))
    ends = Calc(highest, OVER, lowest)
    assert twins_record("how many", [((ends, plain), lines[:2])]) == ({}, {}, {}), "the two ends of one ranking stand one way alone"
    assert twins_record("how many", [((ends, over, turned), lines)])[2] == {"division": ((over, turned),)}, "and the pair beside them is asked"
    chosen = {"r00": 0.6, "r01": 0.1, "r02": 0.2, NONE: 0.1}
    settled = settled_as_asked(chosen, (over, plain, turned), pair, {"qa": 0.1, "qb": 0.85, NONE: 0.05})
    assert abs(settled["r00"] - 0.8 * 0.1 / 0.95) < 1e-9 and abs(settled["r02"] - 0.8 * 0.85 / 0.95) < 1e-9 and settled["r01"] == 0.1 and settled[NONE] == 0.1, settled
    assert settled_as_asked(chosen, (over, plain, turned), pair, {"qa": 0.2, "qb": 0.2, NONE: 0.6}) == chosen
    assert settled_as_asked(chosen, (over, plain), pair, {"qa": 0.1, "qb": 0.85, NONE: 0.05}) == chosen, "a list that holds one of the two is left as it is"
    # through the whole path: the choice takes the first named over the second, the question is asked, and its answer is served
    rows = [["Name", "Sex", "Age"], ["a", "female", 20.0], ["b", "female", 30.0], ["c", "male", 50.0], ["d", "male", 50.0], ["e", "female", 25.0]]
    reading = {"form": "calc", "calc_op": "/", "aggregate": "avg", "measure": "Age", "answer_type": "number", "filter": "Sex", "value": [("'female'", 0.45), ("'male'", 0.45)], "value_count": "2"}

    def rule(name, question, state):
        if name == "division":
            return {next(option for option, line in question["criteria"].items() if line.find('"male"') < line.find('"female"') and option != NONE): 0.9, NONE: 0.05}
        if name == "reading":
            first = next((option for option, line in question["criteria"].items() if "over the average" in line and line.find('"female"') < line.find('"male"')), None)
            return {first or next(option for option in question["criteria"] if option != NONE): 0.85}
        return _counting_rule(reading)(name, question, state)
    said, listed, transport = _all_listed("how many times the average age of female is the average age of male", rows, rule, name="People")
    assert any("division" in body["questions"] for body in transport.bodies), [list(body["questions"]) for body in transport.bodies][-3:]
    assert abs(float(said.rows[0][0]) - 2.0) < 1e-9, (said.rows, said.read_as)


def test_a_number_the_question_writes_twice_is_asked_how_it_bounds() -> None:
    """The outside review of 2026-12-24, its own rule judged by the sweep (Titanic, "how many passengers had more than 2 siblings
    or spouses and more than 2 parents or children aboard"): the one number was read as a value of each column too, and 28
    were counted where none is right. The compared call asks a number the question writes twice once: what it says holds
    of both places."""
    from engine.program.closed import compared_record
    state, questions, numbers = compared_record("more than 2 siblings and more than 2 parents", {"number:2": 0.7})
    assert state == {"question": "more than 2 siblings and more than 2 parents"} and numbers == {"compared_0": "2", "compared_word": "word"} and list(questions) == ["compared_0", "compared_word"]


def test_the_days_a_column_of_plain_years_writes_are_read() -> None:
    """The outside review of 2026-12-24 (Fifa, "how many contracts run out in 2021", 4,558 for 5,204 with no warning): the
    column writes most ends as a year and some as "Jun 30, 2021". Its first cells are years, so it was never asked whether
    it writes dates, and the days stayed text. A column of plain years is asked about its other cells (dates._beside_years).
    Contrast: a column of amounts with a code beside them is not asked."""
    from engine.program.dates import date_columns
    asked = []

    def rule(name, question, state):
        asked.append(state["columns"][name])
        return {"date": 0.9, "other": 0.1}
    rows = [["Player", "Until", "Fee"], *[[name, 2019.0 + at, 10.0 * at] for at, name in enumerate(("Ann", "Bo", "Cy", "Di", "Ed", "Fay", "Gus"))],
            ["Hal", "Jun 30, 2021", "5-A"], ["Ida", "Dec 31, 2022", "7-B"], ["Jo", "2020-08-31", 3.0]]
    _use_fake_reader()
    transport = FakeTransport(rule)
    found = _with_transport(transport, lambda: date_columns(_catalog(rows)))
    assert asked == [{"header": "Until", "examples": ["Jun 30, 2021", "Dec 31, 2022"]}] and len(transport.bodies) == 1, asked
    assert [position for _table, position in found] == [1]


def test_a_stretch_of_time_is_said_of_one_date_or_of_both() -> None:
    """"How many bottles did we sell in September 2015" reads the day of sale, the day of purchase or both, three figures of
    one question, and the choice took both, 377 for 886 (the generated sweep, 2026-12-25). Where a list holds one stretch
    on two dates of its lines and on one of them alone, a closed question beside the choice asks which date it is said of
    (closed.twins_record); where it holds two conditions of two columns either way round, "or" and "and", another
    asks which. The probability of the readings is split by the odds, of two or of three. Contrast: a stretch said of both
    dates; a list without the reading of both asks nothing; two conditions of one column are no such pair."""
    from engine.program.closed import settled_as_asked, twins_record
    from engine.program.language import Agg, Col, Either, Equals, InPeriod, period_from_name
    from engine.program.names import COUNT
    sold, bought, month = Col("t0", 1), Col("t0", 2), period_from_name("2015-09")
    of = lambda *where: Agg(COUNT, None, "t0", where)     # noqa: E731
    on_both, first, second, other = of(InPeriod(sold, month), InPeriod(bought, month)), of(InPeriod(sold, month)), of(InPeriod(bought, month)), of()
    lines = ["sold and bought in 2015-09", "sold in 2015-09", "bought in 2015-09", "every line"]
    question = "how many bottles did we sell in September 2015"
    state, questions, pairs = twins_record(question, [((on_both, first, second, other), lines)])
    assert state == {"question": question} and set(questions) == {"dated"} and pairs == {"dated": ((on_both, first, second),)}, (questions, pairs)
    assert [questions["dated"]["criteria"][option] for option in ("qa", "qb", "qc")] == lines[:3] and set(questions["dated"]["criteria"]) == {"qa", "qb", "qc", NONE}
    _state, questions, pairs = twins_record(question, [((on_both, second, other), [lines[0], lines[2], lines[3]])])
    assert pairs == {"dated": ((on_both, None, second),)} and set(questions["dated"]["criteria"]) == {"qa", "qc", NONE}, "one of the two alone"
    assert twins_record(question, [((first, second, other), lines[1:])]) == ({}, {}, {}) and twins_record(question, [((on_both, other), [lines[0], lines[3]])]) == ({}, {}, {})
    chosen = {"r00": 0.6, "r01": 0.2, "r02": 0.1, "r03": 0.05, NONE: 0.05}
    settled = settled_as_asked(chosen, (on_both, first, second, other), ((on_both, first, second),), {"qa": 0.1, "qb": 0.8, "qc": 0.1, NONE: 0.0})
    assert abs(settled["r01"] - 0.9 * 0.8) < 1e-9 and abs(settled["r00"] - 0.09) < 1e-9 and settled["r03"] == 0.05
    settled = settled_as_asked(chosen, (on_both, first, second, other), ((on_both, None, second),), {"qa": 0.2, "qc": 0.6, NONE: 0.2})
    assert abs(settled["r02"] - 0.7 * 0.75) < 1e-9 and settled["r01"] == 0.2, "a reading not offered keeps its own"
    late, damaged = Equals(Col("t0", 3), "late"), Equals(Col("t0", 4), "damaged")
    either, both = of(Either(late, damaged)), of(late, damaged)
    _state, questions, pairs = twins_record("which came late or damaged", [((either, both, other), ["late or damaged", "late and damaged", "every line"])])
    assert set(questions) == {"both"} and pairs == {"both": ((either, both),)} and questions["both"]["criteria"]["qa"] == "late or damaged"
    assert twins_record("which came late", [((either, other), ["late or damaged", "every line"])]) == ({}, {}, {})


def test_the_table_whose_lines_the_question_asks_about_is_asked_where_two_hold_its_figure() -> None:
    """"How many different customers do we have in all" was counted on one of four regions' orders (629 for 793), "how many
    people live in the three Baltic countries" added up those countries' cities, and "the average life expectancy across
    the countries of South America" counted a country once a city (the generated sweep, 2026-12-25). Where the lists
    hold one reading on two tables or more, a closed question beside the choice shows each table and asks whose lines
    the question is of (closed.tables_record), and splits the reading's probability by it; the share of a table the list
    holds no such reading of is none's. Contrast: with either of them the choice's own split stands. Negative: a reading on one
    table, or two readings that differ in more than their table, ask nothing."""
    from engine.program.closed import settled_by_table, tables_record
    from engine.program.language import Agg, Col, Equals
    from engine.program.names import COUNT, COUNT_DISTINCT, SUM
    orders = [["Order", "Customer", "Region", "Amount"], ["o1", "Ann", "North", 10.0], ["o2", "Bo", "North", 20.0], ["o3", "Ann", "South", 5.0], ["o4", "Cy", "South", 7.0]]
    people = ({"name": "Customers", "rows": [["Customer", "Region", "Since"], ["Ann", "North", 2019.0], ["Bo", "North", 2020.0], ["Cy", "South", 2021.0], ["Di", "South", 2018.0]]},)
    catalog = _catalog(orders, more=people)
    (sold, held), question = (table.id for table in catalog.tables), "how many different customers do we have in the south"
    bought = Agg(COUNT_DISTINCT, Col(sold, 1), sold, (Equals(Col(sold, 2), "South"),))
    known = Agg(COUNT_DISTINCT, Col(held, 0), held, (Equals(Col(held, 1), "South"),))
    alone, other = Agg(SUM, Col(sold, 3), sold), Agg(COUNT, None, sold, (Equals(Col(sold, 1), "South"),))
    state, questions, readings = tables_record(question, [(bought, alone), (known, other)], catalog, "Customers")
    assert readings == ((bought, known),) and set(questions) == {"whose_lines"} and questions["whose_lines"]["criteria"] == {"qa": "Orders", "qb": "Customers", NONE: "either of them"}, questions
    assert state["question"] == question and state["tab in view"] == "Customers" and state["tables"]["qb"] == {
        "tab": "Customers", "lines": 4, "columns": ["Customer", "Region", "Since"], "first lines": ["Ann | North | 2019", "Bo | North | 2020"]}, state
    assert tables_record(question, [(bought, alone)], catalog) == ({}, {}, ()) == tables_record(question, [(bought,), (Agg(COUNT, None, held),)], catalog)
    chosen = {"r00": 0.8, "r01": 0.1, "r02": 0.05, NONE: 0.05}
    settled = settled_by_table(chosen, (bought, known, alone), readings, {"qa": 0.05, "qb": 0.85, NONE: 0.1})
    assert abs(settled["r01"] - (0.85 * 0.9 + 0.1 * 0.1)) < 1e-9 and abs(settled["r00"] - (0.05 * 0.9 + 0.1 * 0.8)) < 1e-9 and settled["r02"] == 0.05
    settled = settled_by_table(chosen, (bought, alone), readings, {"qa": 0.05, "qb": 0.85, NONE: 0.1})
    assert abs(settled["r00"] - (0.05 + 0.1) * 0.8) < 1e-9 and abs(settled[NONE] - (0.05 + 0.85 * 0.8)) < 1e-9, "the asked table's reading is not on this list"
    assert settled_by_table(chosen, (bought, known), readings, {NONE: 1.0}) == chosen and settled_by_table(None, (bought,), readings, {"qa": 1.0}) is None
    # through the whole path: two regions' tabs, each a table of its own, and both together
    north, south = [["Order", "Amount"], ["n1", 10.0], ["n2", 20.0]], ({"name": "South", "rows": [["Order", "Amount"], ["s1", 5.0], ["s2", 7.0], ["s3", 1.0]]},)
    reads = {"form": "agg", "aggregate": "sum", "measure": "Amount", "answer_type": "number"}
    for tabs, total in (("the 2 tabs North, South together", 43.0), ("North", 30.0), ("South", 13.0)):
        said_of = lambda question, tabs=tabs: {next(option for option, told in question["criteria"].items() if told == tabs): 0.97, NONE: 0.02}     # noqa: E731
        rule = _counting_rule(reads, {"whose_lines": said_of})
        said, listed, _transport = _all_listed("total amount", north, rule, name="North", more=south)
        assert said.rows == ((total,),), (tabs, said.rows, list(listed)[:4])


def test_a_line_for_what_is_left_over_is_found_at_the_loading_and_asked_of_with_the_question() -> None:
    """Which state leans on companies the most was "Undistributed", and fifteen states had over 20,000 pilots with
    "Outside United States" among them (the generated sweep, 2026-12-25). The loading asks each text column, one question
    a header, whether one of its texts is of a line for what is left over beside the things it names, and each text so
    found, and those beside it, again by itself; the tables hold them (CatalogTable.leftovers). Each question then asks
    of each such line whether it is one of the things asked about, and one that is not is out of what counts, ranks and
    lists them. Contrastive: "DC", found by the first look alone, is a state by the second; and of every line together
    the total keeps the line. Negative: a column of three texts, or of numbers, is not asked, and a workbook without such
    a line asks nothing with the question."""
    from engine.program.closed import LEFT_NO, LEFT_SHARE, LEFT_TEXT_OPTIONS, LEFTOVER_OPTIONS, left_record, left_text_record, left_texts, leftover_record, leftover_scores
    from engine.program.names import SLOT_LEFTOVER
    states = [["State", "Office", "Tax"], ["Ohio", "East", 50.0], ["Texas", "South", 70.0], ["DC", "East", 5.0], ["Utah", "West", 20.0], ["Maine", "East", 10.0], ["Undistributed [6]", "", 90.0], ["Abroad", "", 30.0]]
    catalog = _catalog(states)
    state, questions, keys = left_record(catalog)
    assert state == {} and [header for header, _texts in keys.values()] == ["state"], "a column of three texts names no list of things, and one of numbers none"
    (key, (_header, texts)), = keys.items()
    assert questions[key]["criteria"][NONE] == LEFT_NO and '"State"' in questions[key]["instructions"] and "7 different texts" in questions[key]["instructions"], questions
    option = {text: f"v{at:02d}" for at, text in enumerate(texts)}
    first = {key: {option["undistributed [6]"]: 0.7, option["dc"]: LEFT_SHARE + 0.1, NONE: 0.15}}
    _state, looks, asked = left_text_record(catalog, first, keys)
    found = {text: name for name, (_header, text) in asked.items()}
    assert {"undistributed [6]", "dc", "abroad", "maine"} <= set(found) and looks[found["abroad"]]["criteria"] == LEFT_TEXT_OPTIONS, "those beside it are asked of too: such lines stand together"
    assert '"Abroad"' in looks[found["abroad"]]["instructions"] and left_text_record(catalog, {key: {NONE: 0.98}}, keys)[1] == {}, "none found, none asked again"
    second = {found["undistributed [6]"]: {"left": 0.95}, found["abroad"]: {"left": 0.65, "own": 0.32}, found["dc"]: {"own": 0.94, "left": 0.05}, found["maine"]: {"own": 0.97}}
    held = left_texts(second, asked)
    assert set(held) == {"state"} and set(held["state"]) == {"undistributed [6]", "abroad"}, held
    # with the question: one question a line, each answer a term of its own
    table = catalog.tables[0]
    assert leftover_record("which state paid the most", catalog) == ({}, {}, {})
    table.leftovers[0] = ("abroad", "undistributed [6]")
    state, questions, lines = leftover_record("which state paid the most", catalog)
    names = {text: coordinate(SLOT_LEFTOVER, Col(table.id, 0).name, text) for text in table.leftovers[0]}
    assert state == {"question": "which state paid the most"} and lines == {"leftover0": (names["abroad"],), "leftover1": (names["undistributed [6]"],)}, lines
    assert '"Undistributed [6]"' in questions["leftover1"]["instructions"] and '"Ohio", "Texas", "DC"' in questions["leftover1"]["instructions"] and questions["leftover1"]["criteria"] == LEFTOVER_OPTIONS
    scores = leftover_scores({"form:rank": 1.0}, lines, {"leftover0": {"out": 0.9, "in": 0.1}, "leftover1": {"out": 0.1, "in": 0.8, NONE: 0.1}})
    assert scores[names["abroad"]] > 0 > scores[names["undistributed [6]"]] and scores["form:rank"] == 1.0
    # through the whole path: found at the loading, asked with the question, out of the ranking and in the total
    def loading(name, question, state):
        if question["criteria"].get(NONE) == LEFT_NO:
            return {next(option for option, text in question["criteria"].items() if text == '"Undistributed [6]"'): 0.9}
        if question["criteria"] == LEFT_TEXT_OPTIONS:
            return {"left": 0.95} if 'Is "Undistributed' in question["instructions"] else {"own": 0.95}
        return {}
    _use_fake_reader()
    transport = FakeTransport(loading)
    prepared = _with_transport(transport, lambda: prepare(_workbook(states, name="Taxes")))
    assert prepared.catalog.tables[0].leftovers == {0: ("undistributed [6]",)} and prepared.leftovers == {"state": ("undistributed [6]",)}, prepared.leftovers
    plain = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(states, name="Taxes")))
    assert not plain.catalog.tables[0].leftovers and plain.leftovers == {}
    ranked, total = {"form": "rank", "direction": "highest", "measure": "Tax", "answer_type": "name", "shown": "State"}, {"form": "agg", "aggregate": "sum", "measure": "Tax", "answer_type": "number"}
    most, less = 'State of the line with the highest Tax on "Taxes"', ' where State is other than "Undistributed [6]"'
    for question, reads, out, line, never in (("which state paid the most tax", ranked, 0.96, most + less, most), ("how much tax was paid in all", total, 0.03, 'the total of Tax on "Taxes"', 'the total of Tax on "Taxes"' + less)):
        def rule(name, asked_of, state, reads=reads, out=out):
            if name.startswith("leftover"):
                return {"out": out, "in": 0.99 - out}
            return loading(name, asked_of, state) or _counting_rule(reads, {})(name, asked_of, state)
        as_it_lies = _as_it_lies(prepared)
        said = _with_transport(FakeTransport(rule), lambda: answer(question, as_it_lies, RequestTables(as_it_lies.catalog)))
        assert line in said.listed_read_as and never not in said.listed_read_as, (question, said.listed_read_as[:4])


def test_a_question_for_all_of_them_in_order_is_read_beside_the_kinds_call() -> None:
    """"Rank the players by touchdowns" was answered with the first of them or the sheet's own order, very likely wrong
    (2026-12-25). A call of its own over the question alone reads whether all of the things are asked for in order, and
    which end stands first; where it reads one, the kinds list holds the whole ranking. Contrastive: where it reads none,
    no list holds one, and the kinds call's body is what it was."""
    from engine.program.closed import DENIED_OPTIONS, DENIED_QUESTION, LIMIT_OPTIONS, LIMIT_QUESTION, SEVERAL_OPTIONS, SEVERAL_QUESTION, SORTED_OPTIONS, SORTED_QUESTION, sorted_record
    question = "rank the clinics by the fee they took, highest first"
    assert sorted_record(question, _catalog([["Clinic", "Fee"], ["Ash", 40.0], ["Birch", 90.0]])) == ({"question": question}, {"whole_order": {"instructions": SORTED_QUESTION, "criteria": {**SORTED_OPTIONS, NONE: "no whole list in order"}},
                                                               "denied": {"instructions": DENIED_QUESTION, "criteria": {**DENIED_OPTIONS, NONE: "it does not"}},
                                                               "limit": {"instructions": LIMIT_QUESTION, "criteria": {**LIMIT_OPTIONS, NONE: "no several figures of one thing held to one limit"}},
                                                               "several": {"instructions": SEVERAL_QUESTION, "criteria": {**SEVERAL_OPTIONS, NONE: "one figure, or none"}}})
    reads = {"form": "rank", "direction": "highest", "measure": "Fee", "shown": "Clinic", "answer_type": "list"}
    for read, held in (("q00", True), (NONE, False)):
        def rule(name, asked_of, state, read=read):
            return {read: 0.97} if name == "whole_order" else _counting_rule(reads, {})(name, asked_of, state)
        said, _listed, transport = _all_listed(question, [["Clinic", "Fee"], ["Ash", 40.0], ["Birch", 90.0], ["Cole", 10.0], ["Dale", 70.0]], rule)
        assert any("by Fee, the highest first" in line for line in said.kinds_read_as) == held, said.kinds_read_as[:5]
        assert not any("the highest first" in line for line in said.late_read_as), said.late_read_as[:5]
        assert sum("whole_order" in body["questions"] for body in transport.bodies) == 1 and all(set(body["questions"]) == {"whole_order", "denied", "limit", "several"} for body in transport.bodies if "whole_order" in body["questions"])


def test_the_sorted_call_reads_the_weeks_quarters_and_decades_a_question_groups_by() -> None:
    """"What were sales per quarter", "which week had the most orders" and "how many films came out in each decade" were
    warned wrong, every one, by the live engine and by this one (made-up orders and films, 2026-12-26: 0 of 10): no form
    held a stretch of the calendar but the month and the year, and no call asked for one. The sorted call, sent for every
    question, carries one question more where a tab holds a column of days (weeks, quarters, half years, decades), and of
    a tab that holds only years asks of decades alone; read, it joins the kinds list's reading as grain:<stretch>, and each
    question's form is listed with its answer. Negative: a sheet with neither is sent the call it was, and where the call
    reads none, no list holds a stretch and the earlier lists are what they were."""
    from engine.program.closed import TIME_GROUPS_OF, kinds_scores, sorted_record
    from engine.program.names import STORED_GRAINS
    assert tuple(TIME_GROUPS_OF.values()) == STORED_GRAINS
    orders = [["Order", "Placed", "Amount"], ["o1", "2024-01-05", 10.0], ["o2", "2024-02-20", 20.0], ["o3", "2024-04-02", 45.0], ["o4", "2024-04-04", 7.0], ["o5", "2024-08-27", 8.0], ["o6", "2024-11-03", 3.0]]
    films = [["Film", "Year", "Gross"], ["Ash", 1994.0, 10.0], ["Birch", 1978.0, 12.0], ["Cedar", 1983.0, 30.0], ["Dogwood", 1989.0, 20.0], ["Elm", 1990.0, 50.0], ["Fir", 1991.0, 40.0]]
    asked = lambda rows: set((sorted_record("sales by quarter", _catalog(rows))[1].get("time_groups") or {"criteria": {}})["criteria"])     # noqa: E731
    assert asked(orders) == {*TIME_GROUPS_OF, NONE} and asked(films) == {"decades", NONE} and asked([["Clinic", "Fee"], ["Ash", 40.0], ["Birch", 90.0]]) == set()
    term = round(W * (math.log(0.9) - math.log(0.05)), 4)
    assert kinds_scores({}, {"time_groups": {"quarters": 0.9, NONE: 0.05}}) == {"grain:quarter": term} and kinds_scores({}, {"time_groups": {"weeks": 0.4, NONE: 0.6}}) == {}
    each = {"form": "breakdown", "aggregate": "sum", "measure": "Amount", "key": "Placed", "answer_type": "number"}
    most = {"form": "rank", "entity": "group", "direction": "highest", "aggregate": "count", "key": "Placed", "answer_type": "date"}
    cases = (("sales by quarter", orders, each, "quarters", 'the total of Amount for each quarter of Placed on "Visits"', (("2024-Q1", 30.0), ("2024-Q2", 52.0), ("2024-Q3", 8.0), ("2024-Q4", 3.0))),
             ("which week had the most orders", orders, most, "weeks", 'the week of Placed with the most lines on "Visits"', (("2024-04-01 to 2024-04-07", 2),)),
             ("which decade had the most films", films, {**most, "key": "Year", "answer_type": "number"}, "decades", 'the decade of Year with the most lines on "Visits"', (("1990s", 3),)))
    for question, rows, wanted, stretch, line, held in cases:
        said, listed, transport = _all_listed(question, rows, _counting_rule(wanted, {"time_groups": lambda _question, read=stretch: {read: 0.9, NONE: 0.05}}))
        assert listed.get(line) == held and line in _late_lines(said)[:3], (question, _late_lines(said)[:4], listed.get(line))
        assert line not in said.late_read_as and (said.kinds or line not in _served_list(said)), (question, "a form of the kinds list on an earlier one")
        assert sum("time_groups" in body["questions"] for body in transport.bodies) == 1, "one question of the sorted call"
        _plain, unread, _transport = _all_listed(question, rows, _counting_rule(wanted))
        assert not any(f"{word} of " in found for found in unread for word in ("quarter", "week", "decade")), (question, unread)


def test_ten_years_with_no_century_are_the_latest_the_sheet_holds() -> None:
    """"Which bridges opened in the 90s" of a sheet from 1874 to 2017 listed the one of 1890, likely correct (made-up bridges,
    2026-12-26). Where a sheet begins ten years so twice, both are offered, and the question says which is meant when
    nothing else is said: the latest."""
    from engine.program.closed import digits_record
    catalog = _catalog([["Bridge", "Opened"], ["Eads", 1874.0], ["Forth", 1890.0], ["Bay", 1936.0], ["Akashi", 1998.0]])
    _state, questions, keys = digits_record("Which bridges opened in the 90s?", catalog)
    assert keys == {"tens_0": "90s"} and list(questions["tens_0"]["criteria"]) == ["y1890", "y1990", NONE]
    assert "'90s', with no century" in questions["tens_0"]["instructions"] and "the latest such ten" in questions["tens_0"]["instructions"]


def test_a_list_wanted_in_order_is_served_in_that_order_though_an_earlier_list_holds_its_names() -> None:
    """"List the workers of May 7 in the order they clocked in" was served Tess, Wes and Uma, as the sheet lists them, likely
    correct: the stock choice decided at 0.957 on the names alone, no reading of its list holding an order, and the kinds
    choice on Uma, Tess and Wes at 0.813 (made-up punches, 2026-12-26). The same names in the order the sorted call reads are
    served over the marks. Contrast: other names than the earlier answer's, or an order the sheet's lines stand in already,
    leave the decision to the marks. Negative: with no order read there is no such list."""
    from engine.program.answer import _in_the_asked_order
    from engine.program.language import Col, Show
    from engine.program.names import LOWEST
    punches = [["Worker", "Clocked in", "Site"], ["Tess", "2024-05-07 09:02", "North"], ["Wes", "2024-05-07 23:10", "South"], ["Uma", "2024-05-07 08:15", "South"]]
    question = "list the workers in the order they clocked in"
    reads = {"form": "show", "shown": "Worker", "answer_type": "list", "key": "Clocked in"}

    def rule(name, asked_of, state, read="q01"):
        if name == "whole_order":
            return {read: 0.97} if read in asked_of["criteria"] else {NONE: 0.97}
        if name == "reading":
            ordered = [option for option, line in asked_of["criteria"].items() if line.startswith('Worker of every line on "Visits", by Clocked in, the earliest first')]
            plain = [option for option, line in asked_of["criteria"].items() if line.startswith('the different Worker on "Visits"') and "where" not in line and "A to Z" not in line]
            return {ordered[0]: 0.80, NONE: 0.15} if ordered else {plain[0]: 0.97, NONE: 0.02} if plain else {NONE: 0.9}
        return _counting_rule(reads, {})(name, asked_of, state)
    said, _listed, _transport = _all_listed(question, punches, rule)
    assert said.kinds and [row[0] for row in said.rows] == ["Uma", "Tess", "Wes"], (said.kinds, said.rows, said.read_as, said.late_read_as[:3], said.kinds_read_as[:3])
    plain, _listed, _transport = _all_listed(question, punches, lambda name, asked_of, state: rule(name, asked_of, state, read=NONE))
    assert not plain.kinds and [row[0] for row in plain.rows] == ["Tess", "Wes", "Uma"] and not any("the earliest first" in line for line in plain.kinds_read_as)
    every = Show("t0", (Col("t0", 0),), (), listing=True, order=LOWEST)
    assert _in_the_asked_order(every, (("Ann",), ("Bo",), ("Cy",)), (("Cy",), ("ann",), ("Bo",))) and _in_the_asked_order(said.program, said.rows, plain.rows)
    assert not _in_the_asked_order(every, (("Ann",), ("Bo",)), (("Ann",), ("Bo",))) and not _in_the_asked_order(every, (("Ann",), ("Bo",)), (("Bo",), ("Cy",))) and not _in_the_asked_order(every, (("Ann",),), (("Ann",),))
    assert not _in_the_asked_order(Show("t0", (Col("t0", 0),), (), listing=True), (("Ann",), ("Bo",)), (("Bo",), ("Ann",))), "a list in no order says none"


MARKS = [["Student", "Maths", "English", "Art", "Absent"], ["Ash", 91.0, 84.0, 88.0, 3.0], ["Bay", 95.0, 62.0, 90.0, 85.0], ["Cole", 45.0, 71.0, 93.0, 2.0], ["Dale", 82.0, 81.0, 40.0, 90.0],
         ["Elm", 30.0, 44.0, 35.0, 5.0], ["Fern", 92.0, 96.0, 99.0, 0.0], ["Gale", 40.0, 49.0, 61.0, 7.0]]


def test_several_figures_of_a_line_are_held_to_one_limit() -> None:
    """"How many students scored above 80 in every subject" was answered with those above 80 in English, and "did anyone score
    90 or more in two subjects" with yes for no (made-up sheets, 2026-12-25). The sorted call reads whether a question
    holds several figures of one thing to one limit and how many of them must meet it; where it does, a call after it
    asks of each number column whether it is one of them, and the kinds list holds the lines whose figures there meet the
    limit: every one, any, at least so many, exactly so many or none. Contrastive: "above 80 in Maths" makes no second
    call and no list holds several columns to a limit; so with one column named of the call. Negative: a way that is not
    likelier than no such limit, a sheet of one number column and a row's total are asked of nothing."""
    from engine.program.closed import LIMIT_OPTIONS, LIMITED_MOST, LIMITED_QUESTION, limited_record, limited_scores
    question, marks = "how many students scored above 80 in every subject", _catalog(MARKS, name="Marks")
    state, questions, named = limited_record(question, marks, {"limit": {"q00": 0.45, NONE: 0.4}})
    assert state == {"question": question, "columns": ["Maths", "English", "Art", "Absent"]}, state
    assert questions == {f"in_{at:02d}": {"instructions": LIMITED_QUESTION.format(header=header), "criteria": {"y": "yes", NONE: "no"}} for at, header in enumerate(state["columns"])}, questions
    assert named == {f"in_{at:02d}": [(marks.tables[0].id, at + 1)] for at in range(4)}, named
    for held in ({"q00": 0.5, NONE: 0.5}, {"q00": 0.3, "q01": 0.3, NONE: 0.35}, {}):
        assert limited_record(question, marks, {"limit": held}) == ({}, {}, {}), held
    asked = lambda rows, **more: limited_record(question, _catalog(rows, **more), {"limit": {"q00": 0.9, NONE: 0.05}})     # noqa: E731
    assert asked([row[:2] for row in MARKS]) == ({}, {}, {}), "one number column"
    totals = [[*row, "Total" if at == 0 else sum(row[1:])] for at, row in enumerate(MARKS)]
    assert asked(totals)[0]["columns"] == state["columns"], asked(totals)[0]
    assert asked(MARKS, name="One", more=[{"name": "Two", "rows": MARKS}])[2]["in_02"] == [("t0", 3), ("t1", 3), ("f0", 4)], "tabs of one layout, and the table they are read together as, are asked of once"
    wide = [["Student", *(f"Test {at}" for at in range(70))], *[[name, *(30.0 + (7 * at * (one + 1)) % 61 for at in range(70))] for one, name in enumerate(("Ash", "Bay", "Cole", "Dale"))]]
    assert len(asked(wide)[1]) == LIMITED_MOST
    # the columns named, two or more of one table, at the least sure of them
    read = lambda *yes: limited_scores({"x": 1.0}, {f"in_{at:02d}": {"y": share, NONE: 0.05} for at, share in enumerate(yes)}, named, {})     # noqa: E731
    assert read(0.9, 0.04, 0.8, 0.01) == {"x": 1.0, "limited:t0=1,3": round(W * (math.log(0.8) - math.log(0.05)), 4)}, read(0.9, 0.04, 0.8, 0.01)
    assert read(0.9, 0.04, 0.04, 0.01) == {"x": 1.0} == read(0.05, 0.05, 0.05, 0.05)
    two = {"in_00": [("t0", 1)], "in_01": [("t0", 2)], "in_02": [("t1", 1)]}
    assert set(limited_scores({}, {field: {"y": 0.9, NONE: 0.05} for field in two}, two, {})) == {"limited:t0=1,2"}, "a column of another table is no second one"
    # "more than half of the subjects": the half is how many of them, and no number a mark is held against; written in digits it is one
    halved = {"limit:half": 5.0, "number:50": 3.0, "number:0.5": 3.0, "stated_share:50": 3.0, "number:90": 4.0}
    both = {field: {"y": 0.9, NONE: 0.05} for field in two}
    assert set(limited_scores(halved, both, two, {})) == {"limit:half", "number:90", "limited:t0=1,2"}
    assert set(limited_scores(halved, both, two, {"number:50": 1.0})) == {"limit:half", "number:90", "number:50", "limited:t0=1,2"}
    assert limited_scores(halved, {}, two, {}) == halved, "no columns read: nothing is taken away"

    def ask(question, comparison, how, columns, **says):
        """(the counts of lines the last list holds, the other lists' lines, the second calls) of a question whose sorted
        call reads ``how`` and whose limited call names ``columns``."""
        more = {"limit": lambda asked: {NONE: 0.05, how: 0.9}, **{f"in_{at:02d}": lambda asked, at=at: {"y": 0.9, NONE: 0.05} if at in columns else {"y": 0.05, NONE: 0.9} for at in range(4)},
                **_compared({number.strip("n"): way for number, way in says.items()})}
        said, listed, transport = _all_listed(question, MARKS, _counting_rule({"form": "agg", "aggregate": "count", "comparison": comparison, "answer_type": "count"}, more), name="Marks")
        fields = [set(body["questions"]) for body in transport.bodies]
        second = [at for at, asked in enumerate(fields) if "in_00" in asked]
        assert all(next(at for at, asked in enumerate(fields) if "limit" in asked) < at for at in second), "asked after the sorted call"
        return {line.partition(' on "Marks" where ')[2]: rows[0][0] for line, rows in listed.items() if line.startswith("the number of lines on")}, said, len(second)
    several = "Maths, English and Art"
    assert list(LIMIT_OPTIONS) == [f"q0{at}" for at in range(9)]
    for text, comparison, how, says, line, count in (
            (question, ">", "q00", {"n80": OVER}, f"each of {several} is above 80", 2), ("how many students scored above 80 in any subject", ">", "q01", {"n80": OVER}, f"any of {several} is above 80", 5),
            ("how many students scored 90 or more in at least 2 subjects", ">=", "q02", {"n90": OR_MORE, "n2": HOW_MANY}, f"at least 2 of {several} are at least 90", 2),
            ("how many students scored below 50 in only one subject", "<", "q03", {"n50": UNDER}, f"exactly 1 of {several} is below 50", 2),
            ("how many students scored below 50 in just 2 subjects", "<", "q03", {"n50": UNDER, "n2": HOW_MANY}, f"exactly 2 of {several} are below 50", 1),
            ("how many students scored below 50 in none of the subjects", "<", "q04", {"n50": UNDER}, f"none of {several} is below 50", 3),
            # more than so many, at most and fewer than so many, and more than half ("over 150 in more than two months", the outside review, 2026-12-26)
            ("how many students scored above 80 in more than 2 subjects", ">", "q05", {"n80": OVER, "n2": OVER}, f"more than 2 of {several} are above 80", 2),
            ("how many students scored below 50 in at most 1 subject", "<", "q06", {"n50": UNDER, "n1": "number or less"}, f"at most 1 of {several} is below 50", 5),
            ("how many students scored below 50 in fewer than 2 subjects", "<", "q07", {"n50": UNDER, "n2": UNDER}, f"fewer than 2 of {several} are below 50", 5),
            ("how many students scored above 80 in more than half of the subjects", ">", "q08", {"n80": OVER}, f"more than half of {several} are above 80", 4)):
        counts, said, second = ask(text, comparison, how, {0, 1, 2}, **says)
        assert counts.get(line) == count and second == 1, (text, second, {line: held for line, held in counts.items() if several in line})
        assert said.kinds_asked and not [held for held in said.late_read_as if f"{several} " in held], (text, "a form of the kinds list")
    for how, columns, calls in ((NONE, {0, 1, 2}, 0), ("q00", {0}, 1), ("q00", set(), 1)):
        counts, said, second = ask("how many students scored above 80 in Maths", ">", how, columns, n80=OVER)
        assert counts.get("Maths is above 80") == 4 and second == calls, (how, columns, second)
        assert not [line for line in _every_list(said) if several in line or "each of" in line], (how, columns)


STALLS = [["Stall", "Region", "Quantity", "Revenue", "Price", "Opened"],
          ["S1", "North", 12.0, 340.5, 4.25, "2024-01-05"], ["S2", "South", 7.0, 210.0, 9.5, "2024-02-11"], ["S3", "North", 31.0, 95.25, 2.75, "2023-03-02"],
          ["S4", "East", 18.0, 402.0, 6.0, "2024-03-19"], ["S5", "South", 23.0, 118.5, 3.5, "2023-07-23"], ["S6", "East", 5.0, 77.0, 11.25, "2024-08-30"]]


def _figures_asked(of, rows=False):
    """The several call's answers: of each column ``of`` names the figures it is asked for, each as likely, of the others
    nothing, and whether how many lines there are is one of the figures."""
    def figures(asked):
        held = next((options for header, options in of.items() if f'the column "{header}"' in asked["instructions"]), ())
        return {**{option: 0.95 / len(held) for option in held}, NONE: 0.03} if held else {NONE: 0.95}
    return {**{f"of_{at:02d}": figures for at in range(8)}, "rows": lambda asked: {"y": 0.95, NONE: 0.03} if rows else {NONE: 0.95}}


def _several_calls(transport):
    """The several calls a transport was sent, each after the sorted call and the lines call it waits for."""
    fields = [set(body["questions"]) for body in transport.bodies]
    calls = [at for at, asked in enumerate(fields) if "rows" in asked]
    assert all(at > next(before for before, asked in enumerate(fields) if name in asked) for at in calls for name in ("several", "each_item")), calls
    return [transport.bodies[at]["questions"] for at in calls]


def test_figures_asked_for_side_by_side_are_one_answer() -> None:
    """"Show total quantity and revenue for each region" was answered with each region's quantity, "how many orders did Ann
    have and what was her total revenue" with the 5, and "what are the lowest and highest math scores" with the 39: 20 of 25
    questions so put over two made-up sheets (2026-12-26). The sorted call reads whether a question asks for two or more
    figures side by side; where it does, a call after it asks of each column which of its figures those are, and the kinds
    list holds them together, of all the lines and for each group. Contrastive: "total revenue for each region" asks for
    one figure: no such call is made and no list holds two. Negative: what the call reads moves neither the stock list nor
    the late list nor their choice, and where it names no figure of any column every list is as it was."""
    several, plain = {"several": lambda asked: {"q00": 0.95, NONE: 0.03}}, {"several": lambda asked: {NONE: 0.97}}
    both, by = "show total quantity and revenue for each region", {"form": "breakdown", "aggregate": "sum", "key": "Region", "answer_type": "number"}

    def ask(question, reads, more):
        said, _listed, transport = _all_listed(question, STALLS, _counting_rule(reads, more), name="Stalls")
        return said, dict(zip(said.kinds_read_as, said.kinds_rows)), transport
    agg = lambda function, measure, answer="number": {"form": "agg", "aggregate": function, "measure": measure, "answer_type": answer}     # noqa: E731
    for question, reads, asked, line, rows in (
            (both, by, _figures_asked({"Quantity": ("sum",), "Revenue": ("sum",)}), "the total of Quantity and the total of Revenue for each Region", (("North", 43.0, 435.75), ("South", 30.0, 328.5), ("East", 23.0, 479.0))),
            ("what are the lowest and the highest price", agg("min", "Price"), _figures_asked({"Price": ("min", "max")}), "the lowest of Price and the highest of Price", ((2.75, 11.25),)),
            ("how many stalls are there and what do they take in all", agg("sum", "Revenue"), _figures_asked({"Revenue": ("sum",)}, rows=True), "the number of lines and the total of Revenue", ((6, 1243.25),)),
            ("when did the first and the last stall open", agg("min", "Opened", "date"), _figures_asked({"Opened": ("min", "max")}), "the earliest of Opened and the latest of Opened", (("2023-03-02", "2024-08-30"),))):
        said, kinds, transport = ask(question, reads, {**several, **asked})
        assert kinds.get(f'{line} on "Stalls"') == rows, (question, [held for held in kinds if " and " in held][:4])
        assert len(_several_calls(transport)) == 1, question
        assert not [held for held in (*_served_list(said), *said.late_read_as) if held == f'{line} on "Stalls"'], (question, "a form of the kinds list")
        # the same question where the sorted call reads one figure: the earlier lists and their choices are the same
        alone, no_kinds, calls = ask(question, reads, plain)
        assert (_served_list(alone), alone.late_read_as) == (_served_list(said), said.late_read_as) and {*_choice_bodies(calls)} <= {*_choice_bodies(transport)}, question
        assert not _several_calls(calls) and f'{line} on "Stalls"' not in no_kinds, question
    one, kinds, transport = ask("total revenue for each region", {**by, "measure": "Revenue"}, plain)
    assert not _several_calls(transport) and 'the total of Revenue for each Region on "Stalls"' in one.listed_read_as and not [line for line in _every_list(one) if " and the total of " in line]
    unnamed, _kinds, transport = ask(both, by, {**several, **_figures_asked({})})
    alone, _kinds, calls = ask(both, by, plain)
    assert len(_several_calls(transport)) == 1 and {*_choice_bodies(transport)} == {*_choice_bodies(calls)} and _every_list(unnamed) == _every_list(alone)


def test_a_figure_of_each_of_several_columns_is_one_row_a_column() -> None:
    """"What is the average score in each subject", over a sheet with a column a subject, asks for one figure of each of
    several items no column names, and "how many students scored below 50 in each subject" counts each column's own numbers:
    both were answered with one figure over all the columns (made-up sheets, 2026-12-26). The lines call reads that a figure
    of each item is asked; where no column names the items, the several call asks which figure of which columns, and the kinds
    list holds one row a column. Contrastive: "the average mark of each student", whose items a column names, asks nothing
    more. Negative: where the lines call reads no figure of each item, neither, and no earlier list holds such a row."""
    each = {"each_item": lambda asked: {"ea": 0.95, NONE: 0.03}}
    subjects = lambda *figures: _figures_asked({name: figures for name in ("Maths", "English", "Art")})     # noqa: E731

    def ask(question, reads, more):
        said, _listed, transport = _all_listed(question, MARKS, _counting_rule({"form": "breakdown", **reads}, more), name="Marks")
        assert not [line for line in (*_served_list(said), *said.late_read_as) if " each of Maths" in line], (question, "a form of the kinds list")
        return dict(zip(said.kinds_read_as, said.kinds_rows)), [list(asked["of_00"]["criteria"]) for asked in _several_calls(transport)]
    for question, reads, more, line, rows in (
            ("what is the average mark in each subject", {"aggregate": "avg", "answer_type": "number"}, subjects("avg"), "the average of each of Maths, English and Art", (("Maths", 67.8571428571429), ("English", 69.5714285714286), ("Art", 72.2857142857143))),
            ("the lowest and the highest mark in each subject", {"aggregate": "min", "answer_type": "number"}, subjects("min", "max"), "the lowest and the highest of each of Maths, English and Art", (("Maths", 30.0, 95.0), ("English", 44.0, 96.0), ("Art", 35.0, 99.0))),
            ("how many students scored below 50 in each subject", {"aggregate": "count", "comparison": "<", "answer_type": "count"}, {**subjects("met"), **_compared({"50": UNDER})},
             "the number of lines with a number below 50 in each of Maths, English and Art", (("Maths", 3), ("English", 2), ("Art", 2)))):
        kinds, calls = ask(question, reads, {**each, **more})
        assert kinds.get(f'{line} on "Marks"') == rows, (question, [held for held in kinds if " each of " in held][:4])
        assert len(calls) == 1 and "met" in calls[0], question
    named = {**each, "each_by": lambda asked: {_option(asked, "Student"): 0.9, NONE: 0.05}}
    unread = {"each_item": lambda asked: {"ea": 0.05, NONE: 0.9}}
    for question, more in (("what is the average mark of each student", named), ("what is the average mark in each subject", unread)):
        kinds, calls = ask(question, {"aggregate": "avg", "answer_type": "number"}, {**more, **subjects("avg")})
        assert calls == [] and not [line for line in kinds if " each of Maths" in line], (question, calls)


def test_which_figures_are_asked_side_by_side_is_read_a_column_at_a_time() -> None:
    """The several call (closed.several_record, several_scores; 2026-12-26) asks one question a column, the number columns
    first, then the days, then the others, and whether the lines are counted: of a column that two figures are asked of the
    reader splits its probability evenly ("the lowest and highest price": 0.49 and 0.49), and each is as likely as both.
    A column that names each line once, or numbers them, counts the lines. Contrastive: one figure alone is no set, and
    where only a figure of each column is asked a column of words is asked of nothing. Negative: what is not likelier than
    none asks nothing, nor does a sheet of one column of days; and no line is counted beside a count of a column's numbers."""
    from engine.program.closed import (OF_SEVERAL_DAYS, OF_SEVERAL_NUMBERS, OF_SEVERAL_QUESTION, SEVERAL_MOST, SEVERAL_ROWS_QUESTION, SEVERAL_SETS_MOST, several_record, several_scores)
    question, stalls, yes = "total quantity and revenue for each region", _catalog(STALLS, name="Stalls"), {"q00": 0.5, NONE: 0.4}
    state, questions, named = several_record(question, stalls, yes, 0.0)
    heads = ["Quantity", "Revenue", "Price", "Opened", "Stall", "Region"]
    assert state == {"question": question, "columns": heads} and list(questions) == [*(f"of_{at:02d}" for at in range(6)), "rows"], (state, list(questions))
    assert [asked["instructions"] for asked in questions.values()] == [*(OF_SEVERAL_QUESTION.format(header=head) for head in heads), SEVERAL_ROWS_QUESTION]
    offered = [{option for option in asked["criteria"] if option != NONE} for asked in questions.values()]
    assert offered == [set(OF_SEVERAL_NUMBERS)] * 3 + [set(OF_SEVERAL_DAYS)] + [{"different"}] * 2 + [{"y"}], offered
    assert named == {f"of_{at:02d}": [("t0", position)] for at, position in enumerate((2, 3, 4, 5, 0, 1))}, named
    assert several_record(question, stalls, {NONE: 0.9}, 2.0)[0]["columns"] == heads[:4], "a figure of each column: of its numbers and its days"
    for held in ({"q00": 0.4, NONE: 0.5}, {"q01": 0.9, NONE: 0.05}, {}):     # one figure; who stands at both ends; nothing read
        assert several_record(question, stalls, held, 0.0) == ({}, {}, {}), held
    towns = _catalog([["Town", "Founded"], ["Ash", "2024-01-05"], ["Bay", "2024-02-07"], ["Cole", "2024-03-01"]])
    assert several_record(question, towns, {NONE: 0.9}, 2.0) == ({}, {}, {}) and several_record(question, towns, yes, 0.0)[0]["columns"] == ["Founded", "Town"]
    twice = several_record(question, _catalog(STALLS, name="One", more=[{"name": "Two", "rows": STALLS}]), yes, 0.0)
    assert len(twice[1]) == 7 and twice[2]["of_00"] == [("t0", 2), ("t1", 2), ("f0", 3)], "tabs of one layout, and the table they are read together as, are asked of once"
    wide = [["Student", *(f"Test {at}" for at in range(70))], *[[name, *(30.0 + (7 * at * (one + 1)) % 61 for at in range(70))] for one, name in enumerate(("Ash", "Bay", "Cole", "Dale"))]]
    assert len(several_record(question, _catalog(wide), yes, 0.0)[1]) == SEVERAL_MOST + 1

    def read(rows=None, each=0.0, catalog=stalls, columns=named, **said):
        """The sets read of the several call's answers, each question none where it is not said."""
        out = several_scores({"x": 1.0}, {**{field: {NONE: 0.97} for field in columns}, "rows": rows or {NONE: 0.97}, **said}, columns, each, catalog)
        assert out.pop("x") == 1.0
        return {name.removeprefix("of_several:t0="): round(score, 4) for name, score in out.items()}
    odds = lambda share, none: round(W * (math.log(share) - math.log(none)), 4)     # noqa: E731
    total, lines = {"sum": 0.9, NONE: 0.05}, {"y": 0.9, NONE: 0.05}
    assert read(of_00=total, of_01={"sum": 0.8, NONE: 0.1}) == {"sum.2+sum.3": odds(0.8, 0.1)}, "at the less sure of the two"
    assert read(of_02={"min": 0.49, "max": 0.49, NONE: 0.01}) == {"max.4+min.4": odds(0.98, 0.01)}
    assert read(of_02={"min": 0.32, "max": 0.32, "avg": 0.32, NONE: 0.04}) == {"avg.4+max.4+min.4": odds(0.96, 0.04)}
    assert read(rows=lines, of_01=total) == {"count+sum.3": odds(0.9, 0.05)} == read(of_04={"different": 0.9, NONE: 0.05}, of_01=total), "a name a line counts the lines"
    assert read(of_05={"different": 0.9, NONE: 0.05}, of_01=total) == {"countd.1+sum.3": odds(0.9, 0.05)}, "regions stand on several lines"
    assert read(of_00=total) == {} == read() and read(each=1.5) == {"several:each": 1.5}
    assert read(rows=lines, of_00={"met": 0.9, NONE: 0.05}, of_01=total) == {"count.2+sum.3": odds(0.9, 0.05)}, "no line is counted beside a count of a column's numbers"
    # a figure it is not sure of makes sets with it and without it, the likelier first, and no more than SEVERAL_SETS_MOST
    unsure = read(of_00=total, of_01=total, of_02={"avg": 0.55, NONE: 0.4})
    assert list(unsure) == ["avg.4+sum.2+sum.3", "sum.2+sum.3"] and unsure["avg.4+sum.2+sum.3"] == odds(0.55, 0.4) > unsure["sum.2+sum.3"] > 0, unsure
    many = read(of_00={"sum": 0.5, NONE: 0.05}, of_01={"sum": 0.52, NONE: 0.05}, of_02={"sum": 0.53, NONE: 0.05}, of_03={"min": 0.54, NONE: 0.05}, of_04={"different": 0.55, NONE: 0.05}, of_05={"different": 0.56, NONE: 0.05}, rows={"y": 0.57, NONE: 0.05})
    assert len(many) == SEVERAL_SETS_MOST, many
    # a column whose figures are one column's over another's may be asked for what it is of the rows together, and the
    # average rate is that or the average of the rows' own, never both
    shops = _catalog([["Shop", "Entered", "Bought", "Rate"], ["Ash", 100.0, 21.0, "21%"], ["Bay", 80.0, 12.0, "15%"], ["Cole", 60.0, 9.0, "15%"], ["Dale", 90.0, 36.0, "40%"]], name="Shops")
    _state, asked, of_shops = several_record("visitors and the rate of all shops", shops, yes, 0.0)
    assert asked["of_02"]["criteria"]["over"] == 'the Rate of the rows it asks about together, or of each group of them: the total of "Bought" over the total of "Entered"', asked["of_02"]
    assert ["over" in asked[f"of_{at:02d}"]["criteria"] for at in range(4)] == [False, False, True, False], asked
    assert read(catalog=shops, columns=of_shops, of_00=total, of_02={"over": 0.8, NONE: 0.1}) == {"ratio.3+sum.1": odds(0.8, 0.1)}
    assert read(catalog=shops, columns=of_shops, of_00=total, of_02={"over": 0.5, "avg": 0.4, NONE: 0.05}) == {"ratio.3+sum.1": odds(0.9, 0.05)}, "the likelier of the two holds what both are read"
    assert read(catalog=shops, columns=of_shops, of_00=total, of_02={"over": 0.02, "avg": 0.93, NONE: 0.05}) == {"avg.3+sum.1": odds(0.9, 0.05)}
    trips = _catalog([["Trip", "Fare", "Status"], *[[7001.0 + at, 4.5 + at * 3 % 7, ("done", "cancelled")[at % 3 == 0]] for at in range(8)]], name="Trips")
    _state, _questions, of_trips = several_record("how many trips were cancelled, and how much fare did they add up to", trips, yes, 0.0)
    for counted in ("met", "different"):
        assert read(catalog=trips, columns=of_trips, of_00={counted: 0.9, NONE: 0.05}, of_01=total) == {"count+sum.1": odds(0.9, 0.05)}, (counted, "the trips' own numbers")


RAINFALL = [["Station", "Altitude", "Jan", "Feb", "Mar", "Apr", "May", "Jun"],
            ["Harbour", 804.0, 88.0, 61.5, 40.0, 22.0, 9.0, 31.0], ["Hilltop", 612.0, 104.0, 97.0, 73.0, 55.5, 47.0, 12.0], ["Airport", 288.0, 71.0, 83.0, 66.0, 18.0, 25.0, 20.0],
            ["Quarry", 455.0, 93.0, 49.0, 81.0, 37.0, 14.0, 6.5]]


def test_the_columns_a_question_reads_together_are_asked_one_by_one() -> None:
    """Nothing in a sheet says that January to June are months and the altitude before them is none: "which was the wettest
    month" was a rank of seven columns that the altitudes led, and "which station had the most rain in total" added each
    station's height to its rain, by the live engine too (2026-12-26). Where the reading holds no one column as what the
    question asks, and holds that it ranks columns or takes a total, an average, a lowest or a highest, a call beside the
    value-set call asks each number column whether it is one of those read together, and the late list reads them as the
    call says. Contrastive: a question of one column ("how much rain fell in March") and a count of lines ask nothing.
    Negative: with no column named the late list is the reading it was, and the stock list is so whatever the call says."""
    from engine.program.closed import LIMITED_MOST, READ_TOGETHER_QUESTION, together_record, together_scores
    question, months = "which was the wettest month", RAINFALL[0][2:]
    wettest = {"form": "rank", "entity": "peer", "direction": "highest", "answer_type": "name"}
    total = {"form": "rank", "aggregate": "sum", "entity": "Station", "key": "Station", "shown": "Station", "direction": "highest", "answer_type": "name"}

    def ask(text, reads, together):
        """(the late list's first line and its rows, what the together call was asked of, every choice's body and lines)."""
        yes = lambda asked: {"y": 0.9, NONE: 0.05} if any(f'the column "{head}"' in asked["instructions"] for head in together) else {"y": 0.05, NONE: 0.9}     # noqa: E731
        said, _listed, transport = _all_listed(text, RAINFALL, _counting_rule(reads, {f"with_{at:02d}": yes for at in range(9)}), name="Rainfall")
        asked = [json.loads(body["input"][len("STATE:\n"):])["columns"] for body in transport.bodies if "with_00" in body["questions"]]
        return (said.late_read_as[0], said.late_rows[0]) if said.late_asked else (said.listed_read_as[0], said.listed_rows[0]), asked, _choice_bodies(transport)
    for text, reads, line, rows, before, height in (
            (question, wettest, 'which of Jan to Jun is highest on "Rainfall"', (("Jan", 356.0),), 'which of Altitude to Jun is highest on "Rainfall"', (("Altitude", 2159.0),)),
            ("which station had the most rain in total", total, 'the Station with the highest total of Jan to Jun added across on "Rainfall"', (("Hilltop", 388.5),),
             'the Station with the highest total of Altitude to Jun added across on "Rainfall"', (("Harbour", 1055.5),))):
        first, asked, choices = ask(text, reads, months)
        assert first == (line, rows) and asked == [RAINFALL[0][1:]], (text, first, asked)
        unread, asked, plain = ask(text, reads, ())
        assert unread == (before, height) and asked == [RAINFALL[0][1:]], (text, unread, asked)
        assert any((body, lines) in plain and lines[1].startswith(f"{before} -> ") and not any(held.startswith(line) for held in lines) for body, lines in choices), (text, "the stock list and its choice")
    for text, reads in (("how much rain fell in March", {"form": "agg", "aggregate": "sum", "measure": "Mar", "answer_type": "number"}), ("how many stations are there", {"form": "agg", "aggregate": "count", "answer_type": "count"})):
        assert ask(text, reads, months)[1] == [], text

    def offered(catalog, **said):
        """The together call's record, where the reading call answers each slot's coordinates so."""
        record = reading_record(question, _stock_reading(question, catalog), catalog, None)
        assert all(set(held) <= set(record.options.get(slot, {}).values()) for slot, held in said.items()), (said, record.options)
        return together_record(question, catalog, record, {slot: {option: held.get(name, 0.0) for option, name in record.options[slot].items()} for slot, held in said.items()})
    rain, peers = _catalog(RAINFALL, name="Rainfall"), {"entity": {"entity:peer": 0.5}}
    state, questions, named = offered(rain, **peers)
    assert state == {"question": question, "columns": RAINFALL[0][1:]} and named == {f"with_{at:02d}": [("t0", at + 1)] for at in range(7)}, (state, named)
    assert questions == {f"with_{at:02d}": {"instructions": READ_TOGETHER_QUESTION.format(header=head), "criteria": {"y": "yes, one of them", NONE: "no"}} for at, head in enumerate(state["columns"])}, questions
    for said, is_asked in (({"entity": {"entity:peer": 0.49}}, False), ({"aggregate": {"aggregate:sum": 0.3, "aggregate:avg": 0.2}}, True), ({"aggregate": {"aggregate:sum": 0.05, "aggregate:count": 0.9}}, False),
                           ({**peers, "measure": {"measure:t0.2": 0.5}}, False), ({**peers, "measure": {"measure:t0.2": 0.49, "measure:t0.3": 0.49}}, True)):
        assert bool(offered(rain, **said)[1]) == is_asked, said
    totals = [[*row, "Total" if at == 0 else sum(row[1:])] for at, row in enumerate(MARKS)]
    assert offered(_catalog(totals), **peers)[0]["columns"] == MARKS[0][1:] and offered(_catalog([row[:3] for row in MARKS]), **peers) == ({}, {}, {}), "no total of the others, and no two columns"
    # of a table whose every column is asked of, the likely ones, and tabs of one layout once
    wide = [["Student", *(f"Test {at}" for at in range(LIMITED_MOST + 1))], *[[name, *(30.0 + (7 * at * (one + 1)) % 61 for at in range(LIMITED_MOST + 1))] for one, name in enumerate(("Ash", "Bay", "Cole", "Dale"))]]
    assert offered(_catalog(wide), **peers) == ({}, {}, {}) and len(offered(_catalog([row[:-1] for row in wide]), **peers)[1]) == LIMITED_MOST
    beside = {"name": "Rainfall", "rows": RAINFALL}
    assert offered(_catalog(wide, name="Tests", more=[beside]), **peers, table={"table:t0": 0.6, "table:t1": 0.3})[0]["columns"] == RAINFALL[0][1:], "the wide table alone is left out"
    marks = _catalog(MARKS, name="Marks", more=[beside])
    for held, columns in (({"table:t0": 0.3, "table:t1": 0.6}, RAINFALL[0][1:] + MARKS[0][1:]), ({"table:t0": 0.9, "table:t1": 0.09}, MARKS[0][1:]), ({"table:t0": 0.04, "table:t1": 0.05}, RAINFALL[0][1:])):
        assert offered(marks, **peers, table=held)[0]["columns"] == columns, held
    alike = offered(_catalog(RAINFALL, name="North", more=[{"name": "South", "rows": RAINFALL}]), **peers)
    assert len(alike[1]) == 7 and alike[2]["with_01"] == [("t0", 2), ("t1", 2), ("f0", 3)], alike[2]
    # the columns named, at the least sure of them: three, or two that the question chooses between
    read = lambda scores, *yes: {name: score for name, score in together_scores(scores, {f"with_{at:02d}": {"y": share, NONE: 0.05} for at, share in enumerate(yes)}, named).items() if name not in scores}     # noqa: E731
    odds = round(W * (math.log(0.8) - math.log(0.05)), 4)
    assert read({}, 0.02, 0.9, 0.8, 0.9) == {"peers:t0=2,3,4": odds} and read({}, 0.02, 0.9, 0.8) == {} == read({}, 0.02, 0.05, 0.05, 0.05)
    assert read({"entity:peer": 1.0}, 0.02, 0.9, 0.8) == {"peers:t0=2,3": odds} and read({"entity:peer": 1.0}, 0.02, 0.9) == {}
    two = {"with_00": [("t0", 1)], "with_01": [("t0", 2)], "with_02": [("t1", 1)]}
    assert together_scores({}, {field: {"y": 0.9, NONE: 0.05} for field in two}, two) == {}, "a column of another table is no third one"


STATES_KEPT = [["Customer", "State", "Plan", "Spend"], ["Acme", "CA", "Pro", 1200.0], ["Birch", "TX", "Basic", 300.0], ["Cole", "OR", "Pro", 950.0], ["Dune", "MA", "Basic", 280.0], ["Elm", "WA", "Basic", 310.0],
               ["Fern", "ME", "Pro", 1100.0], ["Gale", "CA", "Basic", 290.0], ["Holt", "TX", "Pro", 1010.0], ["Iris", "OH", "Basic", 260.0]]


def _keeps(*first, second=(), held=0.9):
    """The meant call's answers: the question keeps the values ``first``, those of ``second`` as its second kind."""
    def of(asked):
        value = asked["instructions"].split('"')[1]
        side = "y" if value in first else "z" if value in second and "z" in asked["criteria"] else NONE
        return {side: held, **({} if side == NONE else {NONE: 0.05})}
    return {f"v{at:03d}": of for at in range(165)}


def test_the_values_a_question_keeps_by_what_they_are_are_one_condition() -> None:
    """"How many customers do we have on the West Coast?" over a column of state codes was all of them, 9 for 4: no value the
    question writes is one, and no reading said which are (made-up sheets, 2026-12-26). Where the reading holds that a
    question restricts a column and names none of its values, a call beside the value-set call asks each value whether the
    question keeps it, and those kept are one condition of the late list, beside the values the question names and in every
    kind of answer; of two kinds set against each other each is a side of one calculation, the first named on its left; one
    value alone is the value it is. Contrastive: a question that writes a value of the column asks nothing, and where every
    value is kept, or none, there is no condition. Negative: the stock list is what it was, whatever the call says."""
    count = {"form": "agg", "aggregate": "count", "filter": "State", "answer_type": "count"}
    spend = {"form": "agg", "aggregate": "sum", "measure": "Spend", "filter": "State", "answer_type": "number"}
    west, east = ("CA", "OR", "WA"), ("MA", "ME")
    set_of = lambda values: f'State is {" or ".join(json.dumps(value) for value in values)}'     # noqa: E731

    def ask(question, reads, more, name="Customers", rows=STATES_KEPT):
        said, listed, transport = _all_listed(question, rows, _counting_rule(reads, more), name=name)
        asked = [json.loads(body["input"][len("STATE:\n"):]) for body in transport.bodies if "v000" in body["questions"]]
        return said, listed, asked, _choice_bodies(transport)
    for question, reads, more, line, rows in (
            ("how many customers do we have on the West Coast", count, _keeps(*west), f'the number of lines on "Customers" where {set_of(west)}', ((4,),)),
            ("what do the New England customers spend in total", spend, _keeps(*east), f'the total of Spend on "Customers" where {set_of(east)}', ((1380.0,),)),
            ("which West Coast customer spends the most", {"form": "rank", "entity": "line", "direction": "highest", "measure": "Spend", "shown": "Customer", "filter": "State", "answer_type": "name"}, _keeps(*west),
             f'Customer of the line with the highest Spend on "Customers" where {set_of(west)}', (("Acme", 1200.0),)),
            ("how many Pro customers are on the West Coast", {**count, "value": "'Pro'", "filter": [("Plan", 0.5), ("State", 0.45)]}, _keeps(*west), f'the number of lines on "Customers" where {set_of(west)} and Plan is "Pro"', ((2,),)),
            ("how many customers do we have in the Midwest", count, _keeps("OH"), 'the number of lines on "Customers" where State is "OH"', ((1,),)),
            ("how much more do customers on the West Coast spend than those in New England", {**spend, "form": "calc", "calc_op": "minus"}, _keeps(*west, second=east),
             f'the total of Spend on "Customers" where {set_of(west)}, minus the total of Spend on "Customers" where {set_of(east)}', ((1370.0,),)),
            ("do we have more customers on the West Coast than in New England", {**count, "form": "check", "quantifier": "versus", "answer_type": "yes_no"}, _keeps(*west, second=east),
             f'whether the number of lines on "Customers" where {set_of(west)} is above the number of lines on "Customers" where {set_of(east)}', (("True",),))):
        _said, listed, asked, choices = ask(question, reads, more)
        assert listed.get(line) == rows, (question, line, dict(list(listed.items())[:6]))
        [state] = asked
        assert state["question"] == question and state["column"] == "State" and state["its values"] == ["CA", "TX", "OR", "MA", "WA", "ME", "OH"] and state["tab"] == "Customers", state
        # negative: the stock list and its choice are those of the question where the call holds no value kept
        _unread, plain, _asked, before = ask(question, reads, _keeps())
        assert not any(' or "' in held for held in plain) and next(iter(plain)) != line, (question, list(plain)[:4])
        assert any(body in before and not any(' or "' in held for held in body[1]) for body in choices), (question, "the stock list")
    # contrastive: a value the question writes is no value to ask of; all of them kept, or none, are no condition
    _said, listed, asked, _choices = ask("how many customers are in TX", {**count, "value": "'TX'"}, _keeps("TX", "OH"))
    assert asked == [] and listed.get('the number of lines on "Customers" where State is "TX"') == ((2,),) and not any(' or "' in line for line in listed), asked
    for kept in ((), tuple(dict.fromkeys(row[1] for row in STATES_KEPT[1:]))):
        _said, listed, asked, _choices = ask("how many customers do we have", count, _keeps(*kept))
        assert len(asked) == 1 and next(iter(listed)) == 'the number of lines on "Customers"' and not any(' or "' in line for line in listed), (kept, list(listed)[:4])


def test_the_values_asked_one_by_one_are_those_of_a_text_column_no_value_of_which_is_named() -> None:
    """The meant call asks of each column of texts the reading holds the question restricts, at MEANT_ASKED or more, and
    names no value of: its values as the sheet writes them, in their order, the header beside each where more columns than
    one are asked of, tabs of one header once. A question that sets two things against each other is offered the second kind
    too. Contrastive: a value the reading holds likely names the column, but where the question compares its values in an
    order ("a B or better") they are asked of all the same. Negative: a column of numbers, of dates, of clock times or of
    lists is not asked of, nor one of one value, nor a printed line's text; and no more than MEANT_VALUES_MOST values
    together, a column taken whole or not at all."""
    from engine.program.closed import MEANT_ASKED, MEANT_NAMED, MEANT_OPTIONS, MEANT_RULE, MEANT_SIDES_OPTIONS, MEANT_SIDES_RULE, MEANT_VALUES_MOST, meant_record
    question = "how many runners are from the West Coast"

    def asked(catalog, **said):
        """The meant call's record, where the reading call answers each slot's coordinates so."""
        record = reading_record(question, _stock_reading(question, catalog), catalog, None)
        fields = {}
        for slot, held in said.items():
            option = {name: key for key, name in record.options[slot].items()}
            fields[slot] = {NONE if name == NONE else option[name]: share for name, share in held.items()}
        return meant_record(question, catalog, record, fields)
    race = [["Runner", "State", "Age", "Joined", "Start", "Clubs", "Grade", "Country"], ["Ann", "CA", 31.0, "2024-01-05", "9:15 AM", "Harriers, Striders", "B", "USA"], ["Bo", "TX", 28.0, "2024-01-19", "6:00 PM", "Striders", "A", "USA"],
            ["Cy", "OR", 45.0, "2024-02-02", "6:30 PM", "Rovers, Harriers", "C", "USA"], ["Di", "ca", 39.0, "2024-02-11", "7:05 AM", "Rovers", "B", "USA"], ["Ed", "WA", 52.0, "2024-02-20", "9:05 PM", "Harriers, Rovers", "A", "USA"], ["Total", "", 195.0, "", "", "", "", ""]]
    catalog = _catalog(race, name="Race")
    table = catalog.tables[0]
    assert [column.kind for column in table.columns[2:4]] == ["number", "date"] and table.in_hours(4) and table.list_columns == (5,) and table.data_mask == 0b11111, "a column of each kind, and a printed total"
    filters = {name: 0.5 for name in (f"filter:t0.{at}" for at in range(8))}
    state, questions, of = asked(catalog, filter=filters)
    assert {held[0] for held in of.values()} == {"Runner", "State", "Grade"}, of     # no number, day, time or list; "USA" on every line sets none apart
    assert [column["column"] for column in state["columns"]] == ["Runner", "State", "Grade"] and state["columns"][0]["its values"] == ["Ann", "Bo", "Cy", "Di", "Ed"], "the total's line is none of them"
    assert [asked_of["instructions"] for asked_of in questions.values()][5:9] == ['State "CA"?', 'State "TX"?', 'State "OR"?', 'State "WA"?'], "one spelling of a value"
    state, questions, of = asked(catalog, filter={"filter:t0.1": MEANT_ASKED})
    assert state == {"question": question, "tab": "Race", "column": "State", "its values": ["CA", "TX", "OR", "WA"], "asked of each value": MEANT_RULE.format(header="State")}
    assert questions == {f"v{at:03d}": {"instructions": f'"{value}"?', "criteria": MEANT_OPTIONS} for at, value in enumerate(("CA", "TX", "OR", "WA"))} and of["v003"] == ("State", "wa", ("t0.1",)), (questions, of)
    assert asked(catalog, filter={"filter:t0.1": MEANT_ASKED - 0.01}) == ({}, {}, {}) == asked(catalog, filter={NONE: 0.9})
    for form in ("form:calc", "form:check"):
        state, questions, _of = asked(catalog, filter={"filter:t0.1": 0.8}, form={form: 0.6})
        assert state["asked of each value"] == MEANT_SIDES_RULE.format(header="State") and questions["v000"]["criteria"] == MEANT_SIDES_OPTIONS, form
    # contrastive: named by one of its values, but compared in an order
    grade = {"filter": {"filter:t0.6": 0.8}, "value": {"value:t0.6=b": 0.7}}
    assert asked(catalog, **grade) == ({}, {}, {}) and asked(catalog, **{**grade, "value": {"value:t0.6=b": 0.39}})[0]["its values"] == ["B", "A", "C"], "under half of what holds the column restricted"
    assert asked(catalog, filter={"filter:t0.6": 0.2}, value={"value:t0.6=b": MEANT_NAMED}) == ({}, {}, {})
    assert asked(catalog, **grade, comparison={"comparison:>=": 0.6, NONE: 0.3})[0]["its values"] == ["B", "A", "C"] and asked(catalog, **grade, comparison={"comparison:>=": 0.3, NONE: 0.6}) == ({}, {}, {})
    # tabs of one header are one column, its values once
    two = _catalog(STATES_KEPT[:5], name="North", more=[{"name": "South", "rows": [["Shop", "State", "Rent"], ["s1", "TX", 5.0], ["s2", "NV", 7.0], ["s3", "CA", 9.0]]}])
    state, _questions, of = asked(two, filter={"filter:t0.1": 0.4, "filter:t1.1": 0.3})
    assert state["its values"] == ["CA", "TX", "OR", "MA", "NV"] and set(of.values()) == {("State", value, ("t0.1", "t1.1")) for value in ("ca", "tx", "or", "ma", "nv")}, (state, of)
    # no more values than may be asked together: the likeliest columns, each whole
    size = 90
    assert size * 2 > MEANT_VALUES_MOST > size + 60
    wide = _catalog([["Code", "Town", "Zone", "Units"], *[[f"c{at:03d}", f"Town {at % size:02d}", f"Zone {at % 60:02d}", float(at)] for at in range(MEANT_VALUES_MOST + 1)]])
    likely = lambda *held: {f"filter:t0.{at}": share for at, share in enumerate(held)}     # noqa: E731
    assert {header: sum(held[0] == header for held in asked(wide, filter=likely(0.5, 0.4, 0.3))[2].values()) for header in ("Code", "Town", "Zone")} == {"Code": 0, "Town": size, "Zone": 60}
    assert asked(wide, filter=likely(0.5)) == ({}, {}, {})


def test_what_the_meant_call_says_of_each_value_is_one_term_on_the_values_kept() -> None:
    """The values a question keeps join the reading as one condition at W times the log odds of the least sure of the
    column's values, in or out: a name of its own (names.meant_name), or the value itself where it is alone. A value nearer
    to even odds than MEANT_UNSURE is kept in one set and left out in another, both offered. Of more values than
    MEANT_LISTED_MOST the condition states those it leaves out, where they are fewer. Contrastive: a table that holds only
    one of the values kept is asked for that one, and one that holds none of them for nothing. Negative: every value kept,
    none kept, or a call without an answer leaves the reading as it was."""
    from engine.program.closed import MEANT_LISTED_MOST, MEANT_UNSURE, meant_scores
    from engine.program.names import SLOT_CALC_LEFT, meant_name, meant_parts
    catalog = _catalog(STATES_KEPT, name="Customers", more=[{"name": "Shops", "rows": [["Shop", "State", "Rent"], ["s1", "OR", 5.0], ["s2", "NV", 7.0], ["s3", "TX", 9.0]]}, {"name": "Labs", "rows": [["Lab", "State", "Staff"], ["l1", "NV", 4.0], ["l2", "UT", 6.0], ["l3", "NV", 8.0]]}])
    values, columns = ("ca", "tx", "or", "ma", "wa"), ("t0.1", "t1.1", "t2.1")
    asked = {f"v{at:03d}": ("State", value, columns) for at, value in enumerate(values)}
    odds = lambda yes, no: math.log(yes) - math.log(no)     # noqa: E731

    def scored(scores=None, **said):
        """The reading with the answers of the call, each value's as {option: probability}, the others left out."""
        fields = {key: said.get(value, {"y": 0.02, NONE: 0.98}) for key, (_header, value, _columns) in asked.items()}
        return {name: score for name, score in meant_scores(scores or {}, fields, asked, catalog).items() if not name.startswith(f"{SLOT_CALC_LEFT}:")}
    yes, sure = {"y": 0.9, NONE: 0.05}, round(W * odds(0.9, 0.05), 4)
    west = scored(ca=yes, wa=yes, **{"or": yes})
    assert west == {meant_name("t0.1", ("ca", "or", "wa")): sure, coordinate(SLOT_VALUE, "t1.1", "or"): sure}, west     # Shops holds one of the three, Labs none
    assert scored(ca=yes) == {coordinate(SLOT_VALUE, "t0.1", "ca"): sure}
    # the least sure value, in or out, says how sure the set is; nearly even, it is in one set and out of the other
    assert scored(ca=yes, wa={"y": 0.8, NONE: 0.2}, tx={"y": 0.03, NONE: 0.9}) == {meant_name("t0.1", ("ca", "wa")): round(W * odds(0.8, 0.2), 4)}
    even = {"y": 0.6, NONE: 0.4}
    assert odds(0.6, 0.4) < MEANT_UNSURE and scored(ca=yes, wa=yes, ma=even) == {meant_name("t0.1", ("ca", "ma", "wa")): round(W * MEANT_UNSURE, 4), meant_name("t0.1", ("ca", "wa")): round(W * MEANT_UNSURE, 4)}
    assert scored(ca=yes, wa=yes, ma={"y": 0.4, NONE: 0.6}) == scored(ca=yes, wa=yes, ma=even), "a value left out as nearly is offered both ways too"
    # two kinds: each a condition, and the first named the left of a calculation
    fields = {key: {"y": 0.9, "z": 0.03} if value in ("ca", "or") else {"z": 0.9, "y": 0.03} if value in ("ma", "tx") else {NONE: 0.9} for key, (_header, value, _columns) in asked.items()}
    sides = meant_scores({}, fields, asked, catalog)
    assert {meant_name("t0.1", ("ca", "or")), meant_name("t0.1", ("ma", "tx"))} <= set(sides), sides
    assert [name for name in sides if name.startswith(f"{SLOT_CALC_LEFT}:t0") or name == coordinate(SLOT_CALC_LEFT, meant_name("t0.1", ("ma", "tx")))] == [] and sides[coordinate(SLOT_CALC_LEFT, meant_name("t0.1", ("ca", "or")))] > 0
    # a coordinate the reading holds higher keeps its score, and what the call does not speak of stays
    kept = meant_name("t0.1", ("ca", "wa"))
    assert scored({kept: 50.0, "form:agg": 2.0}, ca=yes, wa=yes) == {kept: 50.0, "form:agg": 2.0}
    # negative: every value kept, none, no answer
    assert scored({"form:agg": 2.0}, **{value: yes for value in values}) == {"form:agg": 2.0} == scored({"form:agg": 2.0}) == meant_scores({"form:agg": 2.0}, {}, asked, catalog)
    # of many values the few left out
    lands = [f"land {at:02d}" for at in range(MEANT_LISTED_MOST + 3)]
    long = _catalog([["Land", "Offices"], *[[land, float(3 + (7 * at) % 11)] for at, land in enumerate(lands)]])
    of = {f"v{at:03d}": ("Land", land, ("t0.0",)) for at, land in enumerate(lands)}
    said = lambda count: meant_scores({}, {key: yes if land in lands[:count] else {NONE: 0.95, "y": 0.02} for key, (_header, land, _columns) in of.items()}, of, long)     # noqa: E731
    assert meant_name("t0.0", tuple(lands[:MEANT_LISTED_MOST])) in said(MEANT_LISTED_MOST) and meant_name("t0.0", tuple(lands[-2:]), left_out=True) in said(MEANT_LISTED_MOST + 1)
    for name, held in ((meant_name("t0.1", ("ca", "or")), ("t0.1", ("ca", "or"), False)), (meant_name("t0.1", ("ma", "tx"), left_out=True), ("t0.1", ("ma", "tx"), True)), (meant_name("t0.1", ("a=b", "c:d e")), ("t0.1", ("a=b", "c:d e"), False)),
                       (meant_name("t0.1", ("tx",), left_out=True), ("t0.1", ("tx",), True)), (meant_name("t0.1", ("!a", "b")), ("t0.1", ("!a", "b"), False)), (meant_name("t0.1", ("!a",), left_out=True), ("t0.1", ("!a",), True))):
        assert meant_parts(name) == held, name


def test_a_kind_of_every_value_but_one_is_kept_by_the_one_it_leaves_out() -> None:
    """"How many offices do the European countries have" over thirteen European countries and Japan had no answer at all,
    an error: a kind of more than twelve values is kept by those it leaves out, and one alone was read as a value kept
    (2026-12-26). It is every line of the column but that one's, beside another condition too. Contrastive: two left out,
    and a kind of twelve values, which states what it keeps."""
    lands = ["Germany", "France", "Spain", "Italy", "Poland", "Sweden", "Norway", "Greece", "Austria", "Belgium", "Ireland", "Portugal", "Denmark"]
    asked = {"form": "agg", "aggregate": "sum", "measure": "Offices", "filter": "Country", "answer_type": "number"}
    for europe, others, words in ((lands, ["Japan"], 'where Country is other than "Japan"'), (lands, ["Japan", "Kenya"], 'where Country is other than "Japan" or "Kenya"'), (lands[:12], ["Japan"], None)):
        rows = [["Country", "Offices"], *[[land, float(3 + (7 * at) % 11)] for at, land in enumerate(europe + others)]]
        said, listed, _transport = _all_listed("how many offices do the European countries have", rows, _counting_rule(asked, _keeps(*europe)), name="Offices")
        line, answers = next(iter(listed.items()))
        assert answers == ((sum(row[1] for row in rows[1:1 + len(europe)]),),), (line, answers)
        assert line.endswith(words) if words else "other than" not in line and '"Denmark"' not in line and '"Portugal"' in line, line


def test_a_yes_or_a_no_answers_the_question_as_it_is_put() -> None:
    """"Isn't there anyone in Bergen from IT?" was answered No, by whether there is none, and "Didn't York get more shipments
    than Hull?" Yes, by whether York's are fewer, both very likely correct: eleven of 32 questions that ask by denying,
    over made-up sheets; and "Does anyone in the MSA plans get drug coverage through them?" Yes, by whether the enrollees
    are 0 (gv_cms_ma_part_d_monthly_contract_summary; the live engine too, 2026-12-25). What a Yes to the question says,
    of the served check and of what may be so of its figures instead, is asked by itself (closed.yes_record), and the
    likelier is served, at the choice's mark times how likely it is. Contrastive: "are there no orders from the north"
    keeps the reading of none, and a plain question is asked nothing more. Negative: none of the ways being what Yes says,
    the answer stands as it was; of a check of every line the other way is that every line has something else."""
    from dataclasses import replace

    from engine.program import names as N
    from engine.program.closed import YES_QUESTION, says_denied, yes_record, yes_said
    from engine.program.language import Compare, CompareColumns, NotEquals, Rank, Show, is_sound, other_ways, turned
    from engine.program.names import EQ, EVERY, FIGURE_BELOW, GE, GT, IS, LE, LT, NE, NO, SAME, SIZE_BELOW, VERSUS
    catalog = _catalog()
    t, region, amount = catalog.tables[0].id, Col(catalog.tables[0].id, 0), Col(catalog.tables[0].id, 2)
    kept, over = Equals(region, "east"), Compare(amount, GT, 5.0)
    total, base = Agg(SUM, amount, t, (kept,)), Agg(COUNT, None, t, (kept,))
    some = Check(ANY, base)
    assert other_ways(some) == (replace(some, quantifier=NO),) and other_ways(replace(some, quantifier=NO)) == (some,)
    assert [way.op for way in other_ways(Check(VERSUS, total, GT, 100.0))] == [LT, LE] and [way.op for way in other_ways(Check(VERSUS, total, LE, 100.0))] == [GE, GT]
    assert [way.op for way in other_ways(Check(IS, Show(t, (region,), (over,)), EQ, text="east"))] == [NE]
    # "do software publishers beat the rest" was read as whether the two differ (ht_189_89_tab2): any of the three it may say
    assert [way.op for way in other_ways(Check(VERSUS, total, NE, right=Agg(SUM, amount, t)))] == [EQ, GT, LT]
    whole = Agg(SUM, amount, t)
    assert turned(Check(VERSUS, total, GT, right=whole)) == Check(VERSUS, whole, LT, right=total) and turned(Check(VERSUS, total, NE, right=whole)) == Check(VERSUS, whole, NE, right=total)
    assert turned(Check(VERSUS, total, GT, 100.0)) == Check(VERSUS, total, GT, 100.0) and turned(some) == some
    # two columns held against each other by the lines' own condition and by the check: the condition decides it on any
    # sheet (ht_459, "did a smaller share of women disagree in 2018 than in 2016"); a third column's figure is asked of
    earlier, later = Agg(SUM, amount, t, (CompareColumns(amount, GT, Col(t, 1)),)), Agg(SUM, Col(t, 1), t, (CompareColumns(amount, GT, Col(t, 1)),))
    assert not is_sound(Check(VERSUS, earlier, GT, right=later)) and not is_sound(Check(VERSUS, later, LT, right=earlier))
    assert is_sound(Check(VERSUS, earlier, GT, 100.0)) and is_sound(Check(VERSUS, earlier, GT, right=Agg(SUM, amount, t)))
    every = Check(EVERY, Agg(COUNT, None, t, (kept, over)), right=base)
    assert [set(way.left.where) - {kept} for way in other_ways(every)] == [{replace(over, op=LT)}, {replace(over, op=LE)}] and all(way.right == base for way in other_ways(every))
    # a figure that moves goes the other way or not, and one held below a number of its own below zero has no other side a
    # condition says: "does net migration go up every single year" ended in an error
    said_of = lambda claim: Check(EVERY, Agg(COUNT, None, t, (kept, claim)), right=base)     # noqa: E731
    rises, equals, lower = Compare(amount, GT, 0, stepped=True), Compare(amount, EQ, 5.0), Compare(amount, LE, -1.0, below=FIGURE_BELOW)
    assert other_ways(said_of(rises)) == (said_of(replace(rises, op=LT)),) and other_ways(said_of(equals)) == (said_of(replace(equals, op=NE)),) and other_ways(said_of(lower)) == ()
    assert len(other_ways(said_of(Compare(amount, GT, -5.0, below=SIZE_BELOW)))) == 2
    named = Check(EVERY, Agg(COUNT, None, t, (over, kept)), right=Agg(COUNT, None, t, (over,)))
    assert [set(way.left.where) - {over} for way in other_ways(named)] == [{NotEquals(region, "east")}] and other_ways(other_ways(named)[0]) == (named,)
    top = Rank(N.ENTITY_LINE, t, N.HIGHEST, (), amount, (region,))
    assert other_ways(Check(SAME, top, right=replace(top, measure=Col(t, 1)))) == () == other_ways(Check(VERSUS, total, number=100.0, said=("more", "less")))
    state, asked = yes_record("isn't there any", ["whether there is no line", "whether there is any line"])
    assert state == {"question": "isn't there any"} and asked == {"yes_says": {"instructions": YES_QUESTION, "criteria": {"qa": "there is no line", "qb": "there is any line", NONE: "none of these"}}}
    assert yes_said({"yes_says": {"qa": 0.2, "qb": 0.7, NONE: 0.1}}, 2) == [0.2, 0.7] and yes_said({"yes_says": {"qa": 0.2, "qb": 0.3, NONE: 0.5}}, 2) == []
    assert says_denied({"denied": {"q00": 0.6, NONE: 0.4}}) and not says_denied({"denied": {"q00": 0.4, NONE: 0.6}}) and not says_denied({})

    rows = [["Order", "Region"], ["A1", "east"], ["A2", "south"], ["A3", "east"], ["A4", "west"], ["A5", "south"]]

    def served(question, quantifier, denied, says):
        def rule(name, asked_of, state):
            if name == "denied":
                return {"q00": 0.95, NONE: 0.05} if denied else {NONE: 0.97}
            if name == "yes_says":
                wanted = _option(asked_of, says) if says else NONE
                return {wanted: 0.9, **{option: 0.05 for option in asked_of["criteria"] if option not in (wanted, NONE)}}
            if name == "reading":
                wanted = _option(asked_of, none_line if quantifier == "no" else any_line)
                return {wanted: 0.9, NONE: 0.05} if wanted else {NONE: 0.9}
            if name == "quantifier":
                return {next(option for option, said in asked_of["criteria"].items() if said == quantifier): 0.8}
            return _counting_rule({"form": "check", "answer_type": "yes_no", "filter": "Region", "value": "'east'"}, {})(name, asked_of, state)
        said, _listed, transport = _all_listed(question, rows, rule)
        return said, [body for body in transport.bodies if "yes_says" in body["questions"]]
    none_line, any_line = ('whether there is no line on "Visits" where Region is "east"', 'whether there is any line on "Visits" where Region is "east"')
    before, _ = served("aren't there any orders from the east", "no", True, None)
    assert before.read_as == none_line and before.rows == (("False",),), (before.read_as, before.rows)
    put_right, calls = served("aren't there any orders from the east", "no", True, "there is any line")
    assert put_right.read_as == any_line and put_right.rows == (("True",),) and len(calls) == 1, (put_right.read_as, put_right.rows, len(calls))
    assert put_right.listed_programs[put_right.pick] == put_right.program and put_right.listed_rows[put_right.pick] == put_right.rows and put_right.listed_read_as[put_right.pick] == any_line
    assert abs(put_right.mark - before.mark * 0.9 / 0.95) < 1e-9 and put_right.listed_answers[put_right.pick] != before.listed_answers[before.pick], (put_right.mark, before.mark)
    held, calls = served("are there no orders from the east", "no", False, "there is no line")
    assert held.read_as == none_line and held.rows == (("False",),) and len(calls) == 1, (held.read_as, len(calls))
    plain, calls = served("are there any orders from the east", "any", False, None)
    assert plain.read_as == any_line and plain.rows == (("True",),) and not calls, (plain.read_as, len(calls))
    asked_so, calls = served("aren't there any orders from the east", "any", True, "there is any line")
    assert asked_so.read_as == any_line and len(calls) == 1, "asked, and it stands"

    # the choice wavering between a statement and its other way round is asked the same (sa_12s0568: "did poor fathers
    # receive more child support on average than poor mothers did", Yes at 0.73 by whether theirs is below, whether it is
    # above at 0.05); told apart, nothing more is asked
    import engine.program.answer as path
    less, more = Check(VERSUS, total, LT, right=Agg(SUM, amount, t)), Check(VERSUS, total, GT, right=Agg(SUM, amount, t))
    tables = RequestTables(catalog)
    # ("2016 is above 2018" is "2018 is below 2016": ht_459's list held the two orders, not the two ways)
    for left_to_it, asked_more, more in ((0.05, True, more), (0.01, False, more), (0.05, True, turned(more))):
        rows_of = [tuple(map(tuple, path.run(way, tables).rows)) for way in (less, more)]
        lines = [path.read_as(way, catalog) for way in (less, more)]
        held = path.Answer(kind=ANSWERED, program=less, rows=rows_of[0], read_as=lines[0], mass=0.9, uncertain=(), listed_read_as=tuple(lines), listed_rows=tuple(rows_of), listed_answers=("yes", "no"),
                           probabilities={"r00": 0.73, "r01": left_to_it, NONE: 0.07}, tokens=1, listed_programs=(less, more), pick=0, mark=0.9)
        transport = FakeTransport(lambda name, asked_of, state: {_option(asked_of, "is above"): 0.9, _option(asked_of, "is below"): 0.1})
        said = _with_transport(transport, lambda held=held: path._as_yes_says("did the east take more than all of them", held, False, False, catalog, tables))
        assert (said.program in (more, turned(more))) == asked_more and (said.rows == rows_of[1]) == asked_more and len(transport.bodies) == int(asked_more), (left_to_it, said.read_as, len(transport.bodies))
    # and so is a comparison the reading holds no way of ("did Oxford beat Cambridge", db_university): each way it may be
    unread = _with_transport(transport := FakeTransport(lambda name, asked_of, state: {_option(asked_of, "is above"): 0.9, _option(asked_of, "is below"): 0.1}),
                             lambda: path._as_yes_says("did the east take more than all of them", replace(held, probabilities={"r00": 0.9, NONE: 0.05}), False, True, catalog, tables))
    assert unread.program.op == GT and unread.program.left == total and len(transport.bodies) == 1, unread.read_as
    asked_so = transport.bodies[0]["questions"]["yes_says"]["criteria"]
    assert [word in asked_so[option] for option, word in (("qa", "below"), ("qb", "above"), ("qc", "at least"), ("qd", "equal"))] == [True] * 4 and len(asked_so) == 5, asked_so


def test_a_settled_answer_is_not_replaced_by_the_sheet_of_its_items() -> None:
    """"Did Ralph Bell ever share an investigation?" was No at 0.99 on the sheet as it lies, and served Yes from the sheet of
    pairs, every one of his lines there naming no other; and "which producers produced the majority of songs" chose the
    cell "I.N.F.O. & NOVA" over its two names, which the sheet of items brought back (2026-12-25). A settled yes or no
    stands, and so does an answer whose own list holds the other's (answer._in_any_layout). Contrast: an answer the own
    list does not hold is weighed against it, a who that is not settled is the pairs', and a settled figure is as before."""
    import engine.program.answer as path
    from engine.program.language import Show
    from engine.sheet.arranged import BY_ITEM, BY_PAIR
    catalog = _catalog()
    t, region, amount = catalog.tables[0].id, Col(catalog.tables[0].id, 0), Col(catalog.tables[0].id, 2)
    check, who, figure = Check(ANY, Agg(COUNT, None, t, (Equals(region, "east"),))), Show(t, (region,)), Agg(SUM, amount, t)

    def given(kind, program, key, words, mark, items, passed_over=()):
        rows = (((key,),), *(((held,),) for held in passed_over))
        return path.Answer(kind=kind, program=program, rows=((key,),), read_as=words, mass=mark, uncertain=(), listed_read_as=(words,), listed_rows=rows, listed_answers=(key, *passed_over),
                           probabilities={}, tokens=1, listed_programs=(program,), pick=0, mark=mark, items=items)

    def served(way, own, other):
        real, path._answered = path._answered, lambda question, prepared, tables, active_sheet=None, asked=None: {"": own, way: other}[prepared.way]
        try:
            return path.answer("did it", path.Prepared(catalog, None, (), arranged={way: path.Prepared(catalog, None, (), way=way)}), RequestTables(catalog))
        finally:
            path._answered = real
    said = served(BY_PAIR, given(ANSWERED, check, "False", "own", 0.99, BY_PAIR), given(ANSWERED, check, "True", "pairs", 0.74, BY_PAIR))
    assert said.rows == (("False",),) and said.kind == ANSWERED, said
    said = served(BY_PAIR, given(ERRED, who, "Ann Lee, Bo Day", "own", 0.1, BY_PAIR), given(ANSWERED, who, "Bo Day", "pairs", 0.9, BY_PAIR))
    assert said.read_as == "pairs", "a who that is not settled"
    said = served(BY_ITEM, given(ANSWERED, who, "INFO and NOVA", "own", 0.75, BY_ITEM, passed_over=("INFO",)), given(ANSWERED, who, "INFO", "items", 0.95, BY_ITEM))
    assert said.read_as == "own" and said.mark == 0.75, "its own list passed the other over"
    said = served(BY_ITEM, given(ANSWERED, figure, "3", "own", 0.75, BY_ITEM), given(ANSWERED, figure, "5", "items", 0.95, BY_ITEM))
    assert said.read_as == "items" and said.mark < 0.95, "an answer its list does not hold is weighed"


BUDGETS = [["Department", "Budget", "Spent", "Staff"], ["Ales", 12000.0, 9600.0, 6.0], ["Bread", 31000.0, 30100.0, 11.0], ["Cheese", 20500.0, 15100.0, 17.0], ["Dairy", 8800.0, 6100.0, 4.0], ["Eggs", 6400.0, 6200.0, 5.0]]
OVERSPENT = [*BUDGETS[:3], ["Cheese", 20500.0, 21500.0, 17.0], *BUDGETS[4:]]
CREW = [["Name", "Team", "Salary", "Bonus", "Birthday"], ["Ada", "north", 81000.0, 500.0, "1990-03-05"], ["Ben", "north", 77500.0, 300.0, "1985-09-14"], ["Cara", "south", 98000.0, "", "1991-01-18"],
        ["Pia", "south", 56000.0, "", ""], ["Eva", "east", 61500.0, 250.0, "1979-02-11"], ["Finn", "north", 72000.0, 400.0, "1988-10-02"]]


def _picking(rule, needle):
    """``rule`` with the choice sure of the listed reading that holds ``needle``, and of none on a list that holds no such."""
    return lambda name, question, state: (({picked: 0.97, NONE: 0.01} if (picked := _option(question, needle)) else {NONE: 0.95}) if name == "reading" else rule(name, question, state))


def _lists_offered(said, transport):
    """{list: (each line it offers, what it says the line returns)} of an answer's choice calls: stock, late and kinds."""
    out = {}
    for _body, texts in _choice_bodies(transport):
        offered = [(line, given) for line, sep, given in (text.rpartition(" -> answer: ") for text in texts) if sep]
        lines = tuple(line for line, _given in offered)
        out["late" if lines == tuple(said.late_read_as) else "kinds" if lines == tuple(said.kinds_read_as) else "stock"] = offered
    return out


def test_nobody_and_a_blank_cell_are_answers_a_question_can_have() -> None:
    """"Which departments went over budget" where none did listed the ones under it, "who earns more than 200k" everyone who
    earns above 200, and "when is Pia's birthday", her cell blank, gave the next line's (made-up sheets, 2026-12-26: of 35
    such questions no build had one right). A reading no line meets was run, found empty and left off every list. The late
    lists hold it and say so to the choice, in words of their own: nobody, or a blank cell; and so a group none is large
    enough for. Contrastive: the same words where one line is so give that line. Negative: the stock list offers none of
    these, and no list more than three."""
    from engine.program.closed import CELL_BLANK, NOTHING_SO
    from engine.program.decoder import NOTHING_MOST
    over = {"form": "show", "shown": "Department", "answer_type": "list", "filter": [("Spent", 0.5), ("Budget", 0.45)], "comparison": ">"}
    earn = {"form": "show", "shown": "Name", "answer_type": "list", "filter": "Salary", "comparison": ">"}
    teams = {"form": "show", "shown": "Team", "answer_type": "list", "comparison": ">"}
    born = {"form": "show", "shown": "Birthday", "answer_type": "date", "filter": "Name"}
    thousands, counted = {"number_magnitude": _said_so("g03"), "written_magnitude": _said_so("g03")}, {"kept_groups": _said_so("g02")}
    named = lambda name: {"value_set": lambda question: {_option(question, f"Name = '{name}'"): 0.9}}     # noqa: E731
    for question, rows, reads, more, line, answer_rows, offered in (
            ("which departments went over budget", BUDGETS, over, {}, 'the different Department on "Crew" where Spent is above Budget', (), NOTHING_SO), ("which departments went over budget", OVERSPENT, over, {}, 'the different Department on "Crew" where Spent is above Budget', (("Cheese",),), "Cheese"),
            ("who earns more than 200k", CREW, earn, {**thousands, **_compared({"200": OVER})}, 'the different Name on "Crew" where Salary is above 200000', (), NOTHING_SO),
            ("who earns more than 90k", CREW, earn, {**thousands, **_compared({"90": OVER})}, 'the different Name on "Crew" where Salary is above 90000', (("Cara",),), "Cara"),
            ("which teams have more than 10 people", CREW, teams, {**counted, **_compared({"10": OVER})}, 'the different Team on "Crew", each on more than 10 lines', (), NOTHING_SO),
            ("which teams have more than 2 people", CREW, teams, {**counted, **_compared({"2": OVER})}, 'the different Team on "Crew", each on more than 2 lines', (("north",),), "north"),
            ("when is Pia's birthday", CREW, {**born, "value": "'Pia'"}, named("Pia"), 'Birthday on "Crew" where Name is "Pia"', ((None,),), CELL_BLANK),
            ("when is Cara's birthday", CREW, {**born, "value": "'Cara'"}, named("Cara"), 'Birthday on "Crew" where Name is "Cara"', (("1991-01-18",),), "1991-01-18")):
        said, _listed, transport = _all_listed(question, rows, _picking(_counting_rule(reads, more), f"{line} -> answer: {offered}"), name="Crew")
        assert (said.read_as, said.rows) == (line, answer_rows) and said.kind != ERRED and said.mark > 0.5, (question, said.kind, said.mark, said.read_as, said.rows)
        lists = _lists_offered(said, transport)
        assert (line, offered) in lists["kinds" if "each on" in line else "late"], (question, [given for _line, given in lists["late"]])
        nothing = {name: [found for found in held if found[1] in (NOTHING_SO, CELL_BLANK)] for name, held in lists.items()}
        assert not nothing["stock"] and all(len(held) <= NOTHING_MOST for held in nothing.values()), (question, nothing)


def test_a_list_says_three_times_that_nothing_is_so_and_never_of_a_run_that_failed() -> None:
    """Nobody is an answer a list may offer (2026-12-26), and one that says it of everything offers nothing: its three
    likeliest such readings stand (decoder.NOTHING_MOST), after those that returned something, each told as nobody or as a
    blank cell. Contrastive: on the stock list none stands, whatever it says. Negative: a run that failed says nothing at
    all, so it is offered as no answer and takes no other's place; nor does a list of a column that is blank on every line it
    keeps, for the lines are there."""
    from unittest import mock

    import engine.program.verifier as verifier
    from engine.program.answer import _listing
    from engine.program.closed import CELL_BLANK, NOTHING_SO
    from engine.program.decoder import Decoded
    from engine.program.language import Compare, Groups, Show
    from engine.program.names import GT
    from engine.program.scoring import ScoredProgram
    _use_fake_reader()
    prepared = _as_it_lies(_with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(CREW, name="Crew"))))
    t = prepared.catalog.tables[0].id
    name, team, salary, bonus, birthday = (Col(t, at) for at in range(5))
    question, tables, run = "who earns more than 200k", RequestTables(prepared.catalog), verifier.run
    fused = _stock_reading(question, prepared.catalog)

    def offered(*programs, late=True, fails=()):
        """What the list of ``programs``, best first, tells the choice each returns, the runs of ``fails`` refused."""
        def refusing(program, of):
            if program in fails:
                raise ValueError("a value the database refuses")
            return run(program, of)
        decoded = Decoded(tuple(ScoredProgram(program, 10.0 - at, ()) for at, program in enumerate(programs)), len(programs), 1, 1)
        with mock.patch.object(verifier, "run", refusing):
            listed = _listing(question, prepared, tables, fused, None, decoded, {}, late)
        texts = listed.questions["reading"]["criteria"].values() if listed.questions else ()
        return [(line.rpartition(" where ")[2], given) for line, sep, given in (text.rpartition(" -> answer: ") for text in texts) if sep]
    earning = lambda bound: Show(t, (name,), (Compare(salary, GT, float(bound)),), listing=True)     # noqa: E731
    richest, *others = [earning(bound) for bound in (200000, 300000, 400000, 500000, 600000)]
    cara, nobody = ("Salary is above 90000", "Cara"), lambda *bounds: [(f"Salary is above {bound}", NOTHING_SO) for bound in bounds]
    assert offered(richest, *others, earning(90000)) == [cara, *nobody(200000, 300000, 400000)], offered(richest, *others, earning(90000))
    assert offered(richest, *others, earning(90000), late=False) == [cara]
    blank = Show(t, (birthday,), (Equals(name, "pia"),))
    assert offered(blank, earning(90000)) == [cara, ('Name is "Pia"', CELL_BLANK)] and offered(blank, earning(90000), late=False) == [cara]
    large = lambda bound: Groups(t, team, COUNT, (), None, GT, bound, listing=True)     # noqa: E731
    assert [given for _line, given in offered(large(10.0), large(2.0))] == ["north", NOTHING_SO] and [given for _line, given in offered(large(10.0), large(2.0), late=False)] == ["north"]
    # negative: a run that failed, and a column blank on the two lines of the south
    assert offered(richest, earning(90000), fails=(richest,)) == [cara] and offered(richest, *others, fails=(richest, others[0])) == nobody(400000, 500000, 600000)
    assert run(Show(t, (bonus,), (Equals(team, "south"),), listing=True), tables).rows == () and offered(Show(t, (bonus,), (Equals(team, "south"),), listing=True), earning(90000)) == [cara]


def test_nobody_is_weighed_among_the_answers_of_a_sheets_layouts() -> None:
    """A layout's answer that no line is so was passed over where the layouts' answers were weighed, as if it had read
    nothing: any other one's was served at its own mark (2026-12-26). Nobody is an answer like another: it is served
    where it is the likeliest, takes its share of the odds where it is not, and two layouts that both say it say one
    thing, at the better mark. Contrastive: two layouts that name someone each. Negative: a layout that read no query at
    all has nothing to be weighed, and a blank cell is not nobody."""
    import engine.program.answer as path
    from engine.program.language import Compare, Show
    from engine.program.names import GT
    from engine.sheet.arranged import WAYS
    catalog = _catalog()
    t, region, amount = catalog.tables[0].id, Col(catalog.tables[0].id, 0), Col(catalog.tables[0].id, 2)
    who = Show(t, (region,), (Compare(amount, GT, 1e6),), listing=True)

    def given(rows, words, mark, program=who):
        return path.Answer(kind=WARNED, program=program, rows=rows, read_as=words, mass=mark, uncertain=(), listed_read_as=(words,), listed_rows=(rows,), listed_answers=(str(rows),),
                           probabilities={}, tokens=1, listed_programs=(program,), pick=0, mark=mark)

    def served(own, *others):
        ways = {"": own, **dict(zip(WAYS, others, strict=False))}
        real, path._answered = path._answered, lambda question, prepared, tables, active_sheet=None, asked=None: ways[prepared.way]
        try:
            laid = {way: path.Prepared(catalog, None, (), way=way) for way in ways if way}
            said = path.answer("who is", path.Prepared(catalog, None, (), arranged=laid), RequestTables(catalog))
        finally:
            path._answered = real
        return said.read_as, said.rows, round(said.mark, 4)
    odds = lambda mark: mark / (1.0 - mark)     # noqa: E731
    share = lambda best, *others: round(odds(best) / (1.0 + sum(map(odds, (best, *others)))), 4)     # noqa: E731
    east, west = (("East",),), (("West",),)
    assert served(given((), "nobody as it lies", 0.6), given(east, "east by column", 0.5)) == ("nobody as it lies", (), share(0.6, 0.5))
    assert served(given(east, "east as it lies", 0.5), given((), "nobody by column", 0.6)) == ("nobody by column", (), share(0.6, 0.5))
    assert served(given((), "nobody as it lies", 0.5), given(east, "east by column", 0.6)) == ("east by column", east, share(0.6, 0.5)), "it takes its share of the odds"
    assert served(given((), "nobody as it lies", 0.5), given((), "nobody by column", 0.6)) == ("nobody as it lies", (), 0.6), "one answer, at its best mark"
    assert served(given(west, "west as it lies", 0.5), given(east, "east by column", 0.6)) == ("east by column", east, share(0.6, 0.5)), "as any two answers are weighed"
    # negative: no query read, and a blank cell
    assert served(given((), "", 0.5, None), given(east, "east by column", 0.6)) == ("east by column", east, 0.6)
    assert served(given((), "nobody as it lies", 0.6), given(((None,),), "a blank cell by column", 0.5)) == ("nobody as it lies", (), share(0.6, 0.5)), "two answers"


PAYMENTS = [["Monthly payment summary"], ["Organization", "Contracts", "Enrolled"], ["Arbor Health \\1", 12, 410.0], ["Birch Plan", 7, 380.0], ["Cedar Care", 9, 205.0], ["Dogwood", 4, 90.0], [],
            ["\\1 Joined in 2023."], ["Payments reflect enrollments accepted through September 4, 2026."]]


def _asked_of_notes(question, rows, note=None, stated=None, pick="the note at", mark=0.95, held=None, **reads):
    """(the answer, each request's body) of ``question`` over ``rows``: the note call names the option holding ``note``,
    the stated call the one holding ``stated``, and the choice the option holding ``pick`` at ``mark``, where the list has
    it; ``held``: the holding call's answers."""
    def rule(name, asked, state):
        if held is not None and name.startswith("held_"):
            return held.get(name, {"held": 1.0})
        if name in ("note", "stated"):
            wanted = _option(asked, {"note": note, "stated": stated}[name]) if {"note": note, "stated": stated}[name] else None
            return {wanted: 0.9, NONE: 0.05} if wanted else {NONE: 0.95}
        if name == "reading":
            wanted = _option(asked, pick)
            return {wanted: mark, NONE: round(1.0 - mark, 6)} if wanted else {NONE: 0.9}
        found = _option(asked, reads[name]) if name in reads else None
        return {found: 0.8} if found else {NONE: 0.9} if NONE in asked["criteria"] else {}
    _use_fake_reader()
    prepared = _as_it_lies(_with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(rows, name="Payments"))))
    transport = FakeTransport(rule)
    return _with_transport(transport, lambda: answer(question, prepared, RequestTables(prepared.catalog))), transport.bodies


def test_what_a_title_or_a_note_says_is_an_answer() -> None:
    """"Up to what date were enrollments accepted to be counted in this payment?" stands in a note under a payment summary
    and was answered with the heading 'Total "Prepaid" Contracts (1)' (the generated sweep, 2026-12-25). Which title or
    note says it is asked in a call of its own, then which thing of that note, and the note is one of the readings the
    kinds choice weighs. Contrast: where the note call says none, the same sheet's lists and choices are those of a sheet
    whose notes nobody asked of, and no second call is made. Negative: a sheet with nothing around its table is asked
    nothing."""
    asked = "Up to what date were enrollments accepted to be counted in this payment?"
    said, bodies = _asked_of_notes(asked, PAYMENTS, note="enrollments accepted", stated="[September 4, 2026]", form="listed values")
    words = "Payments reflect enrollments accepted through September 4, 2026."
    assert said.kind == ANSWERED and said.kinds and said.rows == (("September 4, 2026", words),), (said.kind, said.rows)
    assert said.read_as == f'what the note at A9 on "Payments" states: September 4, 2026, in "{words}"', said.read_as
    calls = [sorted(body["questions"]) for body in bodies]
    assert calls.count(["note"]) == 1 and calls.count(["stated"]) == 1 and not any("note" in names and len(names) > 1 for names in calls), "calls of their own"
    note_state = json.loads(next(body for body in bodies if "note" in body["questions"])["input"][len("STATE:\n"):])
    assert note_state == {"question": asked, "tables": [{"tab": "Payments", "columns": ["Organization", "Contracts", "Enrolled"], "rows": ["Arbor Health \\1", "Birch Plan", "Cedar Care"]}]}, note_state
    options = next(body for body in bodies if "note" in body["questions"])["questions"]["note"]["criteria"]
    assert options["n01"] == "Joined in 2023. (said of one row or column: Arbor Health \\1)" and list(options) == ["n00", "n01", "n02", NONE], "a sentence an option, with what carries its sign"
    # the note as a whole where no thing of it is asked for alone
    whole, _bodies = _asked_of_notes("What do the payments reflect?", PAYMENTS, note="enrollments accepted", form="listed values")
    assert whole.rows == ((words,),) and whole.read_as == f'what the note at A9 on "Payments" states: "{words}"'
    # contrast: no note answers it
    other, silent = _asked_of_notes("How many contracts does Birch Plan have?", PAYMENTS, form="listed values")
    assert not any("note at" in line or "title at" in line for line in (*other.listed_read_as, *other.late_read_as)) and not any("stated" in body["questions"] for body in silent)
    # negative: nothing stands around the table
    _plain, plain_bodies = _asked_of_notes(asked, [row for row in PAYMENTS[1:6]], form="listed values")
    assert plain_bodies and not any({"note", "stated"} & set(body["questions"]) for body in plain_bodies)


def test_what_one_row_or_column_a_note_is_said_of_is_an_answer() -> None:
    """"Which tax column leaves out what customs collected?" was answered with the note's own sentence, "Excludes excise
    taxes collected by U.S. Customs ...", for the column "Excise taxes [5]" it is said of (gv_irs, 2026-12-25). Contrast: a
    note that two rows share is offered as one of several, and neither row as what it is said of: their note column lists
    them."""
    shared = [PAYMENTS[0], PAYMENTS[1], PAYMENTS[2], PAYMENTS[3], ["Cedar Care \\1", 9, 205.0], *PAYMENTS[5:]]
    told = {}
    for name, rows in (("one", PAYMENTS), ("several", shared)):
        said, bodies = _asked_of_notes("Which organization joined in 2023?", rows, note="Joined in 2023", stated="the note is said of", form="listed values")
        asked = {slot: question["criteria"] for body in bodies for slot, question in body["questions"].items() if slot in ("note", "stated")}
        told[name] = said, asked["note"]["n01"], list(asked["stated"].values())
    said, option, things = told["one"]
    assert said.rows == (("Arbor Health \\1", "Joined in 2023."),) and said.kinds and said.kind == ANSWERED, (said.kind, said.rows)
    assert said.read_as == 'what the note at A8 on "Payments" speaks of: Arbor Health \\1, in "Joined in 2023."', said.read_as
    assert option.endswith("(said of one row or column: Arbor Health \\1)") and any(thing.startswith("Arbor Health \\1: the one row or column") for thing in things), things
    _said, option, things = told["several"]
    assert option == "Joined in 2023. (said of several rows or columns: Arbor Health \\1, Cedar Care \\1)" and not any("Arbor Health" in thing for thing in things), (option, things)


def test_only_a_list_that_holds_a_note_is_told_that_a_reading_may_be_one() -> None:
    """The choice was asked for the reading that "computes" what the question asks: "What does ANSI stand for?" had its
    note at .21 and none at .78, and at .99 once told that an option may give what a note says and shown the thing asked
    for alone (2026-12-25). Every other list's request is byte for byte what it was."""
    from engine.program.closed import CHOICE_INSTRUCTION_WHOLE, CHOICE_SAID, asked_rows, says_note
    from engine.program.decoder import _noted
    from engine.program.language import Show
    catalog = _catalog(PAYMENTS, name="Payments")
    table, said = catalog.tables[0], catalog.said[0]
    figure = Show(table.id, (Col(table.id, 2),), (Equals(Col(table.id, 0), "birch plan"),))
    at = next(line for line in range(len(said.lines)) if said.texts[1][line] == "September 4, 2026")
    note = _noted(said, at)
    assert says_note(note, catalog) and not says_note(figure, catalog)
    rows = (("September 4, 2026", "Payments reflect ..."),)
    assert asked_rows(note, rows, catalog) == [("September 4, 2026",)] and asked_rows(figure, rows, catalog) is rows
    assert answer_key(asked_rows(note, rows, catalog)) == answer_key((("September 4, 2026",),)), "one answer with a cell that holds the thing"
    listed = [("Enrolled where Organization is Birch Plan", ((380.0,),)), ("what the note states", asked_rows(note, rows, catalog))]
    _state, plain = choice_record(catalog, "q", listed, programs=(figure, figure))
    _state, noted = choice_record(catalog, "q", listed, programs=(figure, note))
    assert plain["reading"]["instructions"] == CHOICE_INSTRUCTION_WHOLE and CHOICE_SAID not in CHOICE_INSTRUCTION_WHOLE
    assert noted["reading"]["instructions"] == CHOICE_INSTRUCTION_WHOLE.replace("Choose the reading", CHOICE_SAID + "Choose the reading", 1) != CHOICE_INSTRUCTION_WHOLE
    assert noted["reading"]["criteria"] == plain["reading"]["criteria"] and noted["reading"]["criteria"]["r01"].endswith(f"-> answer: {preview((('September 4, 2026',),))}")


def test_of_more_notes_than_the_call_offers_those_of_the_questions_words_are_kept() -> None:
    from engine.program.closed import NOTE_OPTIONS_MOST, note_line, note_record, stated_record
    rows = [["Site", "Visits"], ["Ash", 4], ["Bay", 5], ["Cove", 6], [], *[[f"The site number {at} was visited in the usual way."] for at in range(100, 100 + NOTE_OPTIONS_MOST)], ["Ferry crossings closed the harbor site on May 3, 2024."]]
    catalog = _catalog(rows)
    _state, questions, options = note_record("When did ferry crossings close the site?", catalog)
    criteria = questions["note"]["criteria"]
    assert len(options) == NOTE_OPTIONS_MOST and any("Ferry crossings" in words for words in criteria.values()), len(options)
    ferry = next(option for option, words in criteria.items() if "Ferry crossings" in words)
    line = note_line({ferry: 0.6, NONE: 0.3}, options)
    assert note_line({ferry: 0.3, NONE: 0.6}, options) is None, "none is likelier"
    state, stated, things = stated_record("When did ferry crossings close the site?", catalog, line)
    assert state["note"] == "Ferry crossings closed the harbor site on May 3, 2024." and list(stated["stated"]["criteria"].values())[:2] == [
        "May 3, 2024: Ferry crossings closed the harbor site on [May 3, 2024].", "2024: Ferry crossings closed the harbor site on May 3, [2024]."], stated
    assert things["s00"] == (line[0], line[1] + 1) and stated_record("q", catalog, (line[0], 0))[1].keys() <= {"stated"}
    # a note that states no date, figure or labelled words is asked nothing more
    quiet = _catalog([["Site", "Visits"], ["Ash", 4], ["Bay", 5], [], ["Closed sites are left out."]])
    assert stated_record("q", quiet, ("s0", 0)) == ({}, {}, {})


def test_an_answer_of_a_note_is_not_weighed_by_what_the_holding_call_was_not_shown() -> None:
    """The day the replacement for a senator who resigned was appointed is read from the note "Appointed April 27, 2011,
    to fill vacancy due to resignation of" the one named, and the holding call, shown no note, found no such person: the
    right answer was marked likely wrong (sa_12s0407, 2026-12-25). Contrast: an answer read from the table's own cells is
    still weighed by it."""
    missing = {"held_whose": {"missing": 0.9, "held": 0.1}}
    asked = "Up to what date were enrollments accepted?"
    kept, _bodies = _asked_of_notes(asked, PAYMENTS, note="enrollments accepted", stated="[September 4, 2026]", held=missing, form="listed values")
    assert kept.kind == ANSWERED and kept.rows[0][0] == "September 4, 2026" and not kept.unheld, (kept.kind, kept.mark)
    # an answer that reads the notes of the lines
    joined, _bodies = _asked_of_notes("Which organization joined in 2023?", PAYMENTS, pick='Organization note is "Joined in 2023."', held=missing, form="listed values", shown="Organization", filter="Organization note", value="Joined in 2023")
    assert joined.rows == (("Arbor Health \\1",),) and joined.kind == ANSWERED and not joined.unheld, (joined.kind, joined.rows, joined.read_as)
    # contrast: the table's own
    own, _bodies = _asked_of_notes("How many enrolled in Birch Plan?", PAYMENTS, pick='Enrolled on "Payments" where Organization is "Birch Plan"', held=missing, form="listed values", shown="Enrolled", filter="Organization", value="Birch Plan")
    assert own.rows == (("380",),) and own.kind != ANSWERED and own.unheld, (own.kind, own.rows, own.read_as)


def test_a_kinds_answer_is_weighed_against_the_choice_that_decided() -> None:
    """The stock choice was undecided on "the notes" and the late choice decided on that same program: neither rule served
    another answer, and the kinds choice, decided on the 5.0 inches the question asks for at .95, was never weighed: the
    whole cell of footnotes was served at .07 (sa_12s0887, 2026-12-25). An earlier choice's mark is the stock one's where it
    decided, else the late one's. Contrast: a kinds mark no higher than the late one's leaves the stock answer."""
    above, own = "where Score is above 240", "where Score is above the average of Score"
    taken = _three_lists((above, 0.5), (above, 0.96), (own, 0.99))
    assert taken.kinds and taken.kind == ANSWERED and taken.read_as.endswith(own) and taken.rows == ((2,),), (taken.kinds, taken.read_as)
    for late, kinds in ((0.99, 0.99), (0.99, 0.96)):
        kept = _three_lists((above, 0.5), (above, late), (own, kinds))
        alone = _two_lists((above, 0.5), (above, late))
        assert kept.kinds_asked and not kept.kinds and (kept.rows, kept.mark, kept.read_as) == (alone.rows, alone.mark, alone.read_as), (late, kinds)


def test_readings_that_begin_alike_are_shown_whole() -> None:
    """A sheet with long headings says its conditions first, so two readings can begin with the same three hundred
    characters and end "is above" and "is below": "Did poor fathers receive more child support on average than poor
    mothers did?" offered the two as one text, and the choice took the wrong one at 0.73 (sa_12s0568; 14 of the 115 lists
    of the generated sweep that hold a comparison two ways did so, 2026-12-25). Lines that read alike where they are cut
    are shown whole in the choice, the twins call and the yes call. Contrast: every other line is cut as before, so a
    list of short or differing lines is asked with the body it had."""
    from engine.program.closed import READ_AS_CHARS, READ_AS_MOST, choice_record, told_apart, yes_record
    where = "the average of support received on \"Child support by the custodial parent's sex, race, marital status, education and income\" where " + "the parent's income is below the poverty line and " * 6
    above, below, short = (f"whether {where}the parent is a father is {way} the same of mothers" for way in ("above", "below", ""))
    other = "whether another thing altogether " + "x" * 400
    assert above[:READ_AS_CHARS] == below[:READ_AS_CHARS] and told_apart([above, below, other, "short"]) == [above, below, other[:READ_AS_CHARS], "short"]
    assert told_apart([above, other]) == [above[:READ_AS_CHARS], other[:READ_AS_CHARS]] and told_apart([]) == []
    assert [len(line) for line in told_apart(["y" * 5_000, "y" * 6_000])] == [READ_AS_MOST] * 2
    rows = (("True",),)
    _state, asked = choice_record(_catalog(), "did they", [(above, rows), (below, rows), (other, rows)])
    criteria = list(asked["reading"]["criteria"].values())
    assert criteria[0] == f"{above} -> answer: True" and criteria[1] == f"{below} -> answer: True" and criteria[2] == f"{other[:READ_AS_CHARS]} -> answer: True"
    _state, asked = yes_record("did they", [above, below])
    assert len(set(asked["yes_says"]["criteria"].values())) == 3


# A timesheet of made-up rows: each shift's clock-in and clock-out (Cy's ends the next day), the hours worked, and the sets
# of the club's match that evening, whose "21:15" is a score
SHIFTS = [["Name", "Date", "Clock in", "Clock out", "Hours", "Sets"],
          ["Ana", "2026-02-23", "8:55", "17:30", "8:05", "21:15"], ["Ben", "2026-02-24", "9:10", "18:05", "7:55", "21:09"], ["Cy", "2026-02-24", "22:00", "6:10", "7:40", "15:21"],
          ["Ana", "2026-03-02", "13:05", "17:00", "3:55", "18:21"], ["Ben", "2026-03-03", "8:15", "12:30", "4:15", "21:19"]]


def _shift_times(name, question, state):
    """What a person reads of SHIFTS at its loading: Clock out ends what Clock in begins, Hours is a length in hours."""
    if name.endswith("_since"):
        return {"c00": 0.95} if name == "c01_since" else {NONE: 0.95}
    return {{"c00": "of_day", "c01": "of_day", "c02": "hours", "c03": NONE}[name]: 0.95} if "of_day" in question["criteria"] else {}


def _asked_of_times(question, wanted, more, rows=SHIFTS, loading=_shift_times, name="Shifts"):
    """(the answer, {read-as line: its rows} of the last list asked on, the transport) of a question over a sheet of times or
    of days, its loading calls answered by ``loading``."""
    _use_fake_reader()
    prepared = _as_it_lies(_with_transport(FakeTransport(loading), lambda: prepare(_workbook(rows, name=name))))
    transport = FakeTransport(_counting_rule(wanted, more))
    said = _with_transport(transport, lambda: answer(question, prepared, RequestTables(prepared.catalog)))
    return said, dict(zip(_late_lines(said), _late_rows(said))), transport


def _said_so(option):
    """A question answered with one option, all but sure."""
    return lambda question: {option: 0.9, NONE: 0.05}


def test_what_the_times_of_a_column_say_is_asked_of_at_the_loading() -> None:
    """"4:08" is eight past four under "Clock in", four hours and eight minutes under "Hours" and a score under "Sets", and
    the cells alone do not tell: read as one number whatever it said, a timesheet's hours could not be held against
    "4 hours" nor added up (the generated sweep, 2026-12-25). The loading asks of each such column what its times say, and
    which column holds the start of what ends at them, and compiles the tab again, with the time between the two a column
    of its own. Contrastive: a column whose cells tell ("8:55 AM", "12m 5s") is asked nothing, and one read as no time
    stays as it was. Negative: a workbook with no times asks nothing, and an answer under the floor changes nothing."""
    from engine.program.closed import TIMES_FLOOR, time_records, times_said
    from engine.sheet import TimesRead
    from engine.sheet.names import IN_HOURS, IN_MINUTES, OF_DAY
    [(state, questions, of)] = time_records(_catalog(SHIFTS, name="Shifts"))
    assert of == [("Shifts", {"c00": 3, "c01": 4, "c02": 5, "c03": 6})] and state["sheet"] == "Shifts" and state["headers"] == SHIFTS[0]
    assert state["columns"]["c02"] == {"header": "Hours", "cells": ["8:05", "7:55", "7:40", "3:55"], "lowest": "3:55", "highest": "8:05"}
    assert set(questions["c02"]["criteria"]) == {OF_DAY, IN_HOURS, IN_MINUTES, NONE} and questions["c02"]["criteria"][IN_HOURS] == "a length of time: 8 hours and 5 minutes"
    assert questions["c01_since"]["criteria"] == {"c00": '"Clock in"', "c02": '"Hours"', "c03": '"Sets"', NONE: "it writes no end, or no column writes when it began"}
    past_a_day = [["Job", "Took"], ["a", "27:30"], ["b", "3:15"], ["c", "41:05"]]
    [(_state, asked, _of)] = time_records(_catalog(past_a_day))
    assert list(asked) == ["c00"] and OF_DAY not in asked["c00"]["criteria"], "no clock shows 41:05, and one column ends nothing"
    # tabs of the same columns are asked of once, for all of them
    months = _catalog(SHIFTS, name="May", more=({"name": "June", "rows": [SHIFTS[0], *SHIFTS[3:]]},))
    [(_state, _questions, of)] = time_records(months)
    assert [tab for tab, _columns in of] == ["May", "June"]
    # a time of day and hours are both hours and minutes, so the likelier of the two where they reach the floor together
    both = {"c00": {OF_DAY: 0.4, IN_HOURS: 0.35, NONE: 0.2}, "c01": {IN_MINUTES: TIMES_FLOOR}, "c02": {IN_MINUTES: TIMES_FLOOR - 0.01}, "c01_since": {"c00": 0.9, NONE: 0.1}, "c02_since": {"c00": 0.5, NONE: 0.4}}
    assert times_said(both, [("Shifts", {"c00": 3, "c01": 4, "c02": 5})]) == {"Shifts": {3: TimesRead(OF_DAY), 4: TimesRead(IN_MINUTES, since=3)}}
    _use_fake_reader()
    transport = FakeTransport(_shift_times)
    table = _with_transport(transport, lambda: prepare(_workbook(SHIFTS, name="Shifts"))).catalog.tables[0]
    assert [(column.name, column.times) for column in table.columns[2:]] == [("Clock in", OF_DAY), ("Clock out", OF_DAY), ("Hours", IN_HOURS), ("Sets", ""), ("Clock out − Clock in", IN_HOURS)]
    assert table.texts[6] == ["8:35", "8:55", "8:10", "3:55", "4:15"] and table.numbers[4][3] == 3 + 55 / 60 and table.numbers[5][0] == 1275.0, "a score is held as before"
    assert sum("c02" in body["questions"] and OF_DAY in body["questions"]["c02"]["criteria"] for body in transport.bodies) == 1, "asked once a workbook"
    unread = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(SHIFTS, name="Shifts"))).catalog.tables[0]
    assert not any(column.times for column in unread.columns) and len(unread.columns) == 6 and unread.numbers[4][0] == 485.0
    told = [["Call", "Began", "Length"], ["a", "8:55 AM", "12m 5s"], ["b", "1:10 PM", "3m 40s"], ["c", "6:00 PM", "9m 0s"]]
    assert time_records(_catalog(told)) == [] and _catalog(told).tables[0].columns[1].times == OF_DAY and time_records(_catalog()) == []


def test_a_stated_number_is_the_time_the_question_says() -> None:
    """"How many shifts came in under 4 hours" was answered 74 for 10 and "clock out later than 8:15" could not be held
    against a cell (the generated sweep, 2026-12-25). A number the question writes is a time of day in either half of the
    day, or so many hours, minutes or seconds, and the clock call reads which; the late list holds the column against it.
    Contrastive: a number it reads as no time is held against no column of hours. Negative: a workbook of no times and no
    days sends no clock call, and the reading call's own body is the same with and without it."""
    from engine.program.closed import STATES_SHARE, clock_fields, clock_record, clock_scores
    from engine.program.words import read_question
    count = {"form": "agg", "aggregate": "count", "answer_type": "count"}
    under = {**count, "comparison": "<", "filter": "Hours"}
    question = "how many shifts came in under 4 hours"
    said, listed, transport = _asked_of_times(question, under, {"timed_0": _said_so("hours"), **_compared({"4": UNDER})})
    assert next(iter(listed.items())) == ('the number of lines on "Shifts" where Hours is below 4:00', ((1,),)) and said.rows == ((1,),)
    [clock] = [body for body in transport.bodies if "timed_0" in body["questions"]]
    assert set(clock["questions"]["timed_0"]["criteria"]) == {"am", "pm", "hours", "minutes", "seconds", NONE} and '"header": "Clock in", "says": "a time of day"' in clock["input"]
    _said, unheld, plain = _asked_of_times(question, under, _compared({"4": UNDER}))
    assert not any("Hours is below" in line for line in unheld), "read as no time"
    reads = lambda sent: [json.dumps(body, sort_keys=True) for body in sent.bodies if "aggregate" in body["questions"]]     # noqa: E731
    assert reads(transport) == reads(plain) != []
    minutes = {**count, "comparison": ">", "filter": "Hours"}
    _said, listed, _transport = _asked_of_times("how many shifts ran over 90 minutes", minutes, {"timed_0": _said_so("minutes"), **_compared({"90": OVER})})
    assert next(iter(listed.items())) == ('the number of lines on "Shifts" where Hours is above 1:30', ((5,),))
    after = {**count, "comparison": ">", "filter": "Clock out"}
    for option, line, kept in (("pm", "17:00", 2), ("am", "5:00", 5)):
        _said, listed, _transport = _asked_of_times("how many clocked out after 5", after, {"timed_0": _said_so(option), **_compared({"5": OVER})})
        assert next(iter(listed.items())) == (f'the number of lines on "Shifts" where Clock out is above {line}', ((kept,),)), option
    # what is asked, and how it joins: by the number itself, and only where the call is sure
    prepared = _with_transport(FakeTransport(_shift_times), lambda: prepare(_workbook(SHIFTS, name="Shifts")))
    record = lambda text, catalog=prepared.catalog: clock_record(text, catalog, read_question(text, catalog, Decoder(catalog), late=True).scores)     # noqa: E731
    _state, questions, numbers = record("the first 3 shifts of over 20 hours after 6:30 pm")
    assert numbers["timed_0"] == "3" and numbers["timed_1"] == "20" and "timed_2" not in questions, "6:30 pm says itself what it is"
    assert set(questions["timed_1"]["criteria"]) == {"pm", "hours", "minutes", "seconds", NONE}, "20 is no hour before noon"
    fields = clock_fields({"timed_0": {NONE: 0.9}, "timed_1": {"hours": STATES_SHARE}, "time_unit": {"u00": 0.05, NONE: 0.9}}, numbers)
    assert clock_scores({"x": 1.0}, fields) == {"x": 1.0, "timed:3=none": W, "timed:20=hours": W} and clock_scores({"x": 1.0}, {"timed:20": {"hours": STATES_SHARE - 0.01}}) == {"x": 1.0}
    assert record("how many items over 4", _catalog([["Item", "Cost"], ["a", 5.0], ["b", 3.0], ["c", 9.0]])) == ({}, {}, {})


def test_a_length_of_time_stated_in_two_parts_is_one_number() -> None:
    """Of an album's songs "longer than 5 and a half minutes" was held as above half a second and answered with all 15 for 5,
    "under 1 hour 12 minutes" as below 12 hours (18 years for 7) and "under 2 and a half hours" as below 2 (WikiTableQuestions'
    training tables, 2026-12-25): each part was a number of its own. The clock call reads the two parts and the engine adds
    them up, as the bound the first of them is read as. Of a column of minutes and seconds the same call reads the unit, so
    "5 minutes" is no 5 seconds. Contrastive: a length of one unit is the number it was, and a part the question writes a
    second time says there what it said. Negative: where the call reads no second part nothing is added up."""
    from engine.program.closed import LENGTH_FIRST, LENGTH_REST, _length_questions, length_in_parts
    counted = lambda column, op: {"form": "agg", "aggregate": "count", "answer_type": "count", "comparison": op, "filter": column}     # noqa: E731
    parts = lambda first, rest: {LENGTH_FIRST: lambda question: {next(o for o, text in question["criteria"].items() if text == first): 0.9, NONE: 0.05},     # noqa: E731
                                 LENGTH_REST: lambda question: {_option(question, rest): 0.9, NONE: 0.05}}
    line = lambda sheet, column, bound: f'the number of lines on "{sheet}" where {column} is {bound}'     # noqa: E731
    _said, listed, _transport = _asked_of_times("how many shifts ran over 7 and a half hours", counted("Hours", ">"), {**parts("7", "a half of one hour"), "timed_0": _said_so("hours"), **_compared({"7": OVER})})
    assert next(iter(listed.items())) == (line("Shifts", "Hours", "above 7:30"), ((3,),)) and not any("Hours is above 7:00" in held or "Hours is above 0:30" in held for held in listed)
    _said, listed, _transport = _asked_of_times("how many shifts came in under 4 hours 20 minutes", counted("Hours", "<"), {**parts("4", "20 minutes, after a number of hours"), **_compared({"4": UNDER, "20": UNDER})})
    assert next(iter(listed.items())) == (line("Shifts", "Hours", "below 4:20"), ((2,),))
    songs = [["Title", "Plays", "Length"], ["Ash", 12.0, "5:43"], ["Birch", 9.0, "5:08"], ["Cedar", 30.0, "4:45"], ["Dogwood", 7.0, "6:06"], ["Elm", 15.0, "5:30"], ["Fir", 4.0, "0:45"]]
    loading = lambda name, question, state: {"minutes": 0.95} if "minutes" in question["criteria"] else {}     # noqa: E731
    asked = lambda question, op, more: _asked_of_times(question, counted("Length", op), more, rows=songs, loading=loading, name="Songs")[1]     # noqa: E731
    halves = asked("how many songs are longer than 5 and a half minutes", ">", {**parts("5", "a half of one minute"), **_compared({"5": OVER})})
    assert halves[line("Songs", "Length", "above 5:30")] == ((2,),) and not any(f"Length is above {other}" in held for held in halves for other in ("5:00", "0:05", "0:00")), "one number, and neither of its parts"
    plain = asked("how many songs are longer than 5 minutes", ">", {"timed_0": _said_so("minutes"), **_compared({"5": OVER})})
    assert next(iter(plain.items())) == (line("Songs", "Length", "above 5:00"), ((4,),)) and not any("Length is above 0:05" in held for held in plain), "5 minutes and no 5 seconds"
    # what is offered, and how the parts join
    questions, named = _length_questions("the 3 trips of under 1 hour 12 minutes", ("hours", "minutes"))
    assert list(named[LENGTH_FIRST].values())[:3] == ["3", "1", "12"] and {"hours|1|0.5", "minutes|60|12", "seconds|60|12", "minutes|60|3"} <= set(named[LENGTH_REST].values()) and NONE in questions[LENGTH_REST]["criteria"]
    assert {"months|12|6", "years|1|0.5", "days|7|3"} <= set(_length_questions("", ("years", "months", "weeks", "days"))[1][LENGTH_REST].values())
    sure = lambda first, rest: {LENGTH_FIRST: {first: 0.9, NONE: 0.05}, LENGTH_REST: {rest: 0.9, NONE: 0.05}}     # noqa: E731
    term = round(W * (math.log(0.9) - math.log(0.05)), 4)
    held = lambda scores, fields, question: tuple({name: round(value, 4) if isinstance(value, float) else value for name, value in of.items() if name not in (LENGTH_FIRST, LENGTH_REST)} for of in length_in_parts(scores, fields, question))     # noqa: E731
    below = {"c01": 0.9}
    assert held({"number:1": 0.3, "number:12": 0.3, "x": 1.0}, {**sure("1", "minutes|60|12"), "compared:1": below, "compared:12": {NONE: 0.9}, "timed:12": {"minutes": 0.9}}, "trips of under 1 hour 12 minutes") == (
        {"x": 1.0, "number:72": term}, {"compared:72": below, "timed:72": {"minutes": 1.0}})
    assert held({"number:2": 0.3, "number:0.5": 5.0, "worded:2": 4.0, "worded:0.5": 5.0}, sure("2", "years|1|0.5"), "loans of over two and a half years") == ({"number:2.5": term, "worded:2.5": 5.0}, {"timed:2.5": {"years": 1.0}})
    assert held({"number:5": 0.3}, sure("5", "minutes|1|0.5"), "the 5 songs of over 5 and a half minutes")[0] == {"number:5": 0.3, "number:5.5": term}
    unread = {"number:1": 0.3, "number:12": 0.3}
    assert held(unread, {LENGTH_FIRST: {"1": 0.9, NONE: 0.05}, LENGTH_REST: {"minutes|60|12": 0.3, NONE: 0.6}}, "1 of 12 trips")[0] == unread and held(unread, {}, "1 of 12 trips") == (unread, {})


def test_a_time_whose_number_is_written_as_a_word_is_read_with_its_unit() -> None:
    """The clock call asked the numbers in digits what they say and no other: of projects "longer than two months" was held
    as above 2 days, of songs in minutes and seconds "three quarters of an hour" as 0.75 seconds, and "longer than a year"
    as nothing at all, the reading call offering no number for "a" and none past twenty (made-up sheets, 2026-12-25). It
    asks which number a time writes as a word and in which unit. Contrastive: where it reads neither ("which three
    songs") the reading is as it was. Negative: a unit with no number, and a number with no unit, say nothing, and a
    length in two parts keeps its own."""
    from engine.program.closed import LENGTH_FIRST, LENGTH_REST, TIMED_WORD, WORD_NUMBER, clock_record, length_in_parts, time_in_words
    counted = lambda column, op: {"form": "agg", "aggregate": "count", "answer_type": "count", "comparison": op, "filter": column}     # noqa: E731
    says = lambda number, unit: {field: lambda question, text=text: {next(o for o, said in question["criteria"].items() if said.startswith(text)): 0.9, NONE: 0.05}     # noqa: E731
                                 for field, text in ((WORD_NUMBER, number), (TIMED_WORD, f"a length of time in {unit}"))}
    songs = [["Title", "Plays", "Length"], ["Ash", 12.0, "5:43"], ["Birch", 9.0, "0:30"], ["Cedar", 30.0, "4:45"], ["Dogwood", 7.0, "6:06"], ["Elm", 15.0, "0:45"], ["Fir", 4.0, "0:50"]]
    loading = lambda name, question, state: {"minutes": 0.95} if "minutes" in question["criteria"] else {}     # noqa: E731
    asked = lambda more, **reads: _asked_of_times("how many songs run for less than three quarters of a minute", {**counted("Length", "<"), **reads}, {**more, **_compared({"word": UNDER})},     # noqa: E731
                                                  rows=songs, loading=loading, name="Songs")[1]
    line = lambda bound: f'the number of lines on "Songs" where Length is {bound}'     # noqa: E731
    listed = asked(says("three quarters", "minutes"), stated_number="0.75")
    assert next(iter(listed.items())) == (line("below 0:45"), ((1,),)) and line("below 0:00.75") not in listed
    assert asked(says("three quarters", "minutes"))[line("below 0:45")] == ((1,),), "a number the reading call reads none of"
    assert line("below 0:00.75") in asked({}, stated_number="0.75"), "with nothing read, as it was"
    # between two dates of a line: "retired within a year of the launch" names no number the reading call offers
    lasted = lambda more: _late_lines(_with_transport(FakeTransport(_counting_rule(counted("Retired", "<"), {"row_length": _said_so("l01"), **more})),     # noqa: E731
                                                      lambda: answer("how many ships were retired less than a year after the launch", ships, RequestTables(ships.catalog))))
    ships = _as_it_lies(_with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(LAUNCHES, name="Ships"))))
    assert any(held.endswith("where Retired is fewer than 1 year after Launched") for held in lasted(says("one", "years")))
    assert not any("after Launched" in held for held in lasted({}))
    # what is offered, and how the two join
    _state, questions, named = clock_record("which ships sailed for two years", _catalog(LAUNCHES, name="Ships"), {})
    assert list(named[TIMED_WORD].values()) == ["days", "weeks", "months", "years"] and {"0.25", "1", "40", "90"} <= set(named[WORD_NUMBER].values()) and NONE in questions[WORD_NUMBER]["criteria"]
    term = round(W * (math.log(0.9) - math.log(0.05)), 4)
    years, one = {"years": 0.9, "days": 0.02, NONE: 0.05}, {"1": 0.9, NONE: 0.05}
    held = lambda scores, **fields: tuple({name: round(value, 4) if isinstance(value, float) else value for name, value in of.items() if name not in (TIMED_WORD, WORD_NUMBER)} for of in time_in_words(scores, fields))     # noqa: E731
    assert held({"x": 1.0, "number:3": 2.0}, timed_word=years, word_number=one) == ({"x": 1.0, "number:3": 2.0, "number:1": term, "worded:1": term}, {"timed:1": years})
    assert held({"number:1": 9.0}, timed_word=years, word_number=one)[0] == {"number:1": 9.0, "worded:1": term}
    for unread in ({"timed_word": years}, {"word_number": one}, {"timed_word": {"years": 0.3, NONE: 0.6}, "word_number": one}, {}):
        assert held({"number:3": 2.0}, **unread) == ({"number:3": 2.0}, {}), unread
    _scores, said = length_in_parts({}, {TIMED_WORD: {"hours": 0.9, NONE: 0.05}, LENGTH_FIRST: {"2": 0.9, NONE: 0.05}, LENGTH_REST: {"hours|1|0.5": 0.9, NONE: 0.05}}, "over two and a half hours")
    assert time_in_words({}, said) == ({}, said) and said["timed:2.5"] == {"hours": 1.0}


def test_a_figure_is_served_in_the_unit_asked_though_the_stock_list_holds_it_in_none() -> None:
    """"How many minutes of Pim's songs are there?" was answered 17:02: the stock reading reads no unit, its list holds the
    figure alone, at a mark of 0.970, and the late list's 17.03 minutes stood at 0.967 (made-up sheets, 2026-12-25). Where
    both choices decide and the late one is the stock one's figure in the asked unit, it is served. Contrastive: another
    figure in that unit, and a figure stated in no unit of time, are held to the marks as before."""
    from engine.program.answer import _in_the_asked_unit
    from engine.program.language import Stated
    reads = _counting_rule({"form": "agg", "aggregate": "sum", "answer_type": "sum", "measure": "Hours"}, {"time_unit": _said_so("u01")})

    def rule(late):
        """The choice of a person who asks for minutes: the stock list's total of Hours, the late list's line ``late``."""
        def chosen(name, question, state):
            if name != "reading":
                return reads(name, question, state)
            whole = next(option for option, text in question["criteria"].items() if text.startswith('the total of Hours on "Shifts" -> '))
            return {_option(question, late): 0.85} if _option(question, late) else {whole: 0.9}
        return chosen
    _use_fake_reader()
    prepared = _as_it_lies(_with_transport(FakeTransport(_shift_times), lambda: prepare(_workbook(SHIFTS, name="Shifts"))))
    served = lambda late: _with_transport(FakeTransport(rule(late)), lambda: answer("how many minutes were worked in all", prepared, RequestTables(prepared.catalog)))     # noqa: E731
    said = served('the total of Hours on "Shifts", in minutes')
    assert said.rows == ((1910.0,),) and said.read_as == 'the total of Hours on "Shifts", in minutes' and said.kind == ANSWERED, (said.rows, said.read_as)
    assert served('the average of Hours on "Shifts", in minutes').rows == (("31:50",),), "another figure, at the lower mark"
    total, other = Agg("sum", Col("t0", 4), "t0"), Agg("avg", Col("t0", 4), "t0")
    assert _in_the_asked_unit(Stated(total, time="minutes"), total) and _in_the_asked_unit(Stated(total, time="weeks"), total)
    assert not any(_in_the_asked_unit(later, total) for later in (Stated(other, time="minutes"), Stated(total, places=1), total, other))


def test_a_part_of_the_day_and_the_unit_an_answer_is_asked_in() -> None:
    """"How many of the missed ones were morning appointments" states no hour, and "how many minutes were worked on 20
    February" asks 235 of a cell that writes 3:55 (the generated sweep, 2026-12-25). The clock call reads the part of the
    day a question names, as the hours it runs between, for the kinds list alone, and the unit its answer is asked in, for
    both later lists. Contrastive: with neither read, no list holds an hour or a unit."""
    from engine.program.closed import DAY_PART, clock_scores
    from engine.program.names import SLOT_HOUR_BEFORE, SLOT_HOUR_FROM, SLOT_TIME_UNIT
    began = {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Clock in"}
    question, line = "how many shifts began in the afternoon", 'the number of lines on "Shifts" where the time of Clock in is from 12:00 up to 18:00'
    said, listed, _transport = _asked_of_times(question, began, {DAY_PART: _said_so("p01")})
    assert said.kinds_asked and next(iter(listed.items())) == (line, ((1,),))
    said, listed, _transport = _asked_of_times(question, began, {})
    assert not any("the time of Clock in" in line for line in listed)
    term = round(W * (math.log(0.9) - math.log(0.05)), 4)
    held = lambda part: {name: round(score, 4) for name, score in clock_scores({}, {DAY_PART: {part: 0.9, NONE: 0.05}}).items()}     # noqa: E731
    assert held("p01") == {coordinate(SLOT_HOUR_FROM, 12): term, coordinate(SLOT_HOUR_BEFORE, 18): term}
    assert held("p00") == {coordinate(SLOT_HOUR_BEFORE, 12): term} and held("p02") == {coordinate(SLOT_HOUR_FROM, 18): term}, "the morning, the evening"
    worked = {"form": "agg", "aggregate": "sum", "answer_type": "sum", "measure": "Hours"}
    said, listed, transport = _asked_of_times("how many minutes were worked in all", worked, {"time_unit": _said_so("u01")})
    assert said.late_asked and next(iter(listed.items())) == ('the total of Hours on "Shifts", in minutes', ((1910.0,),))
    assert clock_scores({}, {"time_unit": {"u01": 0.05, NONE: 0.9}}) == {} and list(clock_scores({}, {"time_unit": {"u04": 0.9, NONE: 0.05}})) == [coordinate(SLOT_TIME_UNIT, "weeks")]
    _said, listed, _transport = _asked_of_times("how many minutes were worked in all", worked, {})
    assert not any(line.endswith("in minutes") for line in listed)


# A form's answers, of which Ana and Cy each gave two on one day, and jobs that begin and end at a moment
RESPONSES = [["Timestamp", "Name", "Rating"], ["7/19/2021 21:49", "Ana", 4.0], ["7/20/2021 9:02", "Ben", 5.0], ["7/19/2021 8:15", "Ana", 3.0], ["7/21/2021 17:30", "Cy", 2.0], ["7/22/2021 9:02", "Ben", 5.0], ["7/21/2021 6:05", "Cy", 1.0]]
JOBS = [["Job", "Started", "Ended"], ["j1", "2024-02-10 09:15", "2024-02-10 17:40"], ["j2", "2024-02-10 08:30", "2024-02-10 08:05"], ["j3", "2024-02-10 18:05", "2024-02-11 02:00"], ["j4", "2024-02-12 07:00", "2024-02-12 07:45"]]


def test_the_clock_call_asks_of_a_days_time_only_where_a_sheet_writes_one() -> None:
    """A day with a time beside it is two things to a question, and nothing asked which of them it means: "how many jobs
    ended on a later day than they started" counted a job of eight hours, and "which customers placed their first order in
    2025" listed everyone who ordered in it (made-up sheets, 2026-12-26). The clock call asks whether an answer's day comes
    with its time (stamps), whether two days of a line are held by the day alone (held_days) and whether a thing is taken
    by its own first or last day (own_day), the first for both later lists and the others for the kinds list alone.
    Contrastive: read by the moment, or by neither end, the lists hold what they held; and of an answer that holds a moment
    the likelier of the two says whether its hour belongs, whatever none holds ("show each person's latest response time":
    time 0.21, day 0.03, none 0.76, on a form's answers). Negative: each is asked only of a workbook that has what it is
    of: days with a time, two columns of them on one tab, a day written at all."""
    from engine.program.closed import HELD_DAYS, KINDS_CLOCK, OWN_DAY, STAMPS, clock_record, clock_scores
    offers = {STAMPS: {"time", "day"}, HELD_DAYS: {"days", "moments"}, OWN_DAY: {"first", "last"}}
    cut = lambda *places: [[cell[:10] if line and at in places else cell for at, cell in enumerate(row)] for line, row in enumerate(JOBS)]     # noqa: E731
    visits = ({"name": "Visits", "rows": [["Visit", "Seen"], ["v1", "2021-07-19 21:49"], ["v2", "2021-07-20 09:02"], ["v3", "2021-07-21 09:02"]]},)
    for what, catalog, asked in (("one column of moments", _catalog(RESPONSES), (STAMPS, OWN_DAY)), ("two of them", _catalog(JOBS), (STAMPS, HELD_DAYS, OWN_DAY)), ("one on each of two tabs", _catalog(RESPONSES, more=visits), (STAMPS, OWN_DAY)),
                                 ("days beside moments", _catalog(cut(1)), (STAMPS, OWN_DAY)), ("days alone", _catalog(cut(1, 2)), (OWN_DAY,)), ("days beside times of day", _catalog(SHIFTS), (OWN_DAY,)),
                                 ("times of day alone", _catalog([[row[0], *row[2:]] for row in SHIFTS]), ()), ("neither", _catalog([["Item", "Cost"], ["a", 5.0], ["b", 3.0], ["c", 9.0]]), ())):
        _state, questions, _named = clock_record("which came first", catalog, {})
        assert {field: set(questions[field]["criteria"]) - {NONE} for field in offers if field in questions} == {field: offers[field] for field in asked}, what
    # what each answer joins the reading as
    scored = lambda **fields: {name: round(score, 4) for name, score in clock_scores({}, fields).items()}     # noqa: E731
    for hour, day, none, joins in ((0.9, 0.05, 0.05, True), (0.21, 0.03, 0.76, True), (0.1, 0.3, 0.6, False), (0.4, 0.4, 0.2, False), (0.0, 0.0, 1.0, False)):
        assert scored(stamps={"time": hour, "day": day, NONE: none}) == ({"stamp:time": W} if joins else {}), (hour, day, none)
    assert [scored(held_days={"days": share, "moments": 0.9 - share, NONE: 0.1}) for share in (0.51, 0.5, 0.0)] == [{"pair:by_day": W}, {}, {}]
    term = round(W * (math.log(0.9) - math.log(0.05)), 4)
    assert [scored(own_day={end: 0.9, NONE: 0.05}) for end in ("first", "last")] == [{"own_day:first": term}, {"own_day:last": term}] and scored(own_day={"first": 0.05, NONE: 0.9}) == {}
    assert clock_scores({"x": 1.0}, {}) == {"x": 1.0} and {HELD_DAYS, OWN_DAY} < KINDS_CLOCK and STAMPS not in KINDS_CLOCK
    # two moments of a line, through the whole path
    pair = {"form": "agg", "aggregate": "count", "answer_type": "count", "pair_first": "Ended", "pair_second": "Started"}
    for question, says, words, other, kept in (("how many jobs ended on a later day than they started", {HELD_DAYS: _said_so("days")}, "on a later day than", "after", 1),
                                               ("how many jobs ended after they started", {HELD_DAYS: _said_so("moments")}, "after", "on a later day than", 3), ("how many jobs ended after they started", {}, "after", "on a later day than", 3)):
        said, listed, _transport = _all_listed(question, JOBS, _counting_rule(pair, {"line_pair": _said_so("pa"), **says}), name="Jobs")
        line = lambda way: f'the number of lines on "Jobs" where Ended is {way} Started'     # noqa: E731
        assert said.kinds_asked and listed.get(line(words)) == ((kept,),) and line(other) not in listed and line(words) not in said.late_read_as, (question, says, list(listed)[:4])
    # a thing by its own first day
    orders = [["Order", "Customer", "Ordered on"], ["o1", "Ann", "2025-02-03"], ["o2", "Bob", "2025-03-05"], ["o3", "Ann", "2025-03-09"], ["o4", "Cy", "2025-03-20"], ["o5", "Bob", "2025-04-02"]]
    placed = {"form": "show", "answer_type": "list", "listing": "every", "shown": "Customer", "filter": "Ordered on", "stated_period": "2025-03"}
    plain = 'the different Customer on "Orders" where Ordered on falls in 2025-03'
    for end, kept in (("first", ("Bob", "Cy")), ("last", ("Ann", "Cy"))):
        said, listed, _transport = _all_listed(f"which customers placed their {end} order in March 2025", orders, _counting_rule(placed, {OWN_DAY: _said_so(end)}), name="Orders")
        assert said.kinds_asked and next(iter(listed.items())) == (f'the different Customer on "Orders" whose {end} Ordered on falls in 2025-03', tuple((name,) for name in kept)), (end, list(listed.items())[:2])
        assert plain in said.late_read_as and not any("whose first" in held or "whose last" in held for held in said.late_read_as), end


def test_when_is_answered_with_its_time_and_on_which_days_with_the_days() -> None:
    """"When did Ann log in" gave one day for two logins of it, and "when was the last login" the day alone (made-up sheets,
    2026-12-26). Where the clock call reads that the hour belongs in the answer, the later lists give the moment: of the
    first or the last of all, of each person's, of the newest person's, and of each that a list holds, which then says it
    tells their times.
    Contrastive: "on which days did Ana respond" is answered with each day once on every list, and her first day with the
    day. Negative: no clock call reaches the stock list, which tells no times apart and calls no list one that does."""
    ana = {"measure": "Timestamp", "filter": "Name", "value": "Ana"}
    first, each, listed_ = {"form": "agg", "aggregate": "min", "answer_type": "date", **ana}, {"form": "breakdown", "aggregate": "max", "answer_type": "date", "measure": "Timestamp", "key": "Name"}, {"form": "show", "answer_type": "list", "listing": "yes", "shown": "Timestamp", **ana}
    hour, day = {"time": 0.21, "day": 0.03, NONE: 0.76}, {"time": 0.05, "day": 0.9, NONE: 0.05}
    earliest, latest, days, times = (f'{words} on "Responses"{of}' for words, of in (("the earliest of Timestamp", ' where Name is "Ana"'), ("the latest of Timestamp for each Name", ""), ("the different Timestamp", ' where Name is "Ana"'),
                                                                                    ("the different Timestamp, each with its time of day", ' where Name is "Ana"')))
    for question, reads, shares, line, rows in (
            ("when did Ana first respond", first, hour, earliest, (("2021-07-19 08:15",),)), ("on which day did Ana first respond", first, day, earliest, (("2021-07-19",),)),
            ("show each person's latest response time", each, hour, latest, (("Ana", "2021-07-19 21:49"), ("Ben", "2021-07-22 09:02"), ("Cy", "2021-07-21 17:30"))),
            ("show the day of each person's latest response", each, day, latest, (("Ana", "2021-07-19"), ("Ben", "2021-07-22"), ("Cy", "2021-07-21"))),
            ("when did Ana respond", listed_, hour, times, (("2021-07-19 21:49",), ("2021-07-19 08:15",))), ("on which days did Ana respond", listed_, day, days, (("2021-07-19",),))):
        said, _listed, transport = _all_listed(question, RESPONSES, _picking(_counting_rule(reads, {"stamps": lambda asked, shares=shares: shares}), f"{line} -> answer:"), name="Responses")
        assert (said.kind, said.read_as, said.rows) == (ANSWERED, line, rows), (question, said.kind, said.read_as, said.rows)
        lists = _lists_offered(said, transport)
        told = {name: {held for held, _given in offered if "each with its time of day" in held} for name, offered in lists.items()}
        assert lists["stock"] and not told["stock"] and bool(told["late"]) is (line == times), (question, told)
        if reads is listed_:
            assert dict(lists["stock"])[days] == "2021-07-19" and (days in dict(lists["late"])) is (line == days), question
    # and on the kinds list, whose forms the clock call reads too: a thing taken by its own first day
    newest = {"form": "rank", "entity": "group", "direction": "highest", "aggregate": "min", "key": "Name", "measure": "Timestamp", "answer_type": "name"}
    for shares, given in ((hour, "2021-07-21 06:05"), (day, "2021-07-21")):
        said, listed, _transport = _all_listed("who is our newest respondent, and since when", RESPONSES, _counting_rule(newest, {"own_day": _said_so("first"), "stamps": lambda asked, shares=shares: shares}), name="Responses")
        assert said.kinds_asked and listed.get('the Name whose earliest Timestamp is the latest on "Responses"') == (("Cy", given),), (given, list(listed.items())[:3])


def test_which_moment_began_what_another_ends_is_asked_at_the_loading() -> None:
    """"Which job took the longest" over starts and ends that write their day ("2024-02-10 09:15") was counted in days, 0 for
    every job of one day (made-up jobs, 2026-12-26). As of times of day, the loading asks of each of two such columns which
    other one writes when that same thing began, and the length between the two is a column the question is answered from.
    Contrastive: with neither read as the other's start the tab stays as it was, and no list holds a length. Negative: one
    column of moments, columns of days alone and fewer than three lines that write both are asked nothing."""
    from engine.program.closed import TIMES_FLOOR, time_records, times_said
    from engine.sheet import TimesRead
    from engine.sheet.names import IN_HOURS
    [(state, questions, of)] = time_records(_catalog(JOBS, name="Jobs"))
    assert of == [("Jobs", {"c00": 2, "c01": 3})] and list(questions) == ["c00_since", "c01_since"] and [set(questions[f"{column}_since"]["criteria"]) for column in ("c00", "c01")] == [{"c01", NONE}, {"c00", NONE}], (of, questions)
    assert state["columns"]["c01"] == {"header": "Ended", "cells": ["2024-02-10 08:05", "2024-02-10 17:40", "2024-02-11 02:00", "2024-02-12 07:45"], "lowest": "2024-02-10 08:05", "highest": "2024-02-12 07:45"}, state["columns"]["c01"]
    assert times_said({"c00_since": {NONE: 0.9}, "c01_since": {"c00": TIMES_FLOOR}}, of) == {"Jobs": {3: TimesRead(since=2)}} and not times_said({"c01_since": {"c00": TIMES_FLOOR - 0.01}}, of).get("Jobs")
    for rows in (JOBS[:3], [row[:2] for row in JOBS], [[cell[:10] for cell in row] for row in JOBS]):
        assert time_records(_catalog(rows, name="Jobs")) == [], rows[1]
    began = lambda name, question, state: {"c00": 0.95} if name == "c01_since" else {}     # noqa: E731
    longest, whole = {"form": "rank", "answer_type": "name", "entity": "line", "direction": "highest", "measure": "Ended − Started", "shown": "Job"}, {"form": "agg", "aggregate": "sum", "answer_type": "number", "measure": "Ended − Started"}
    for question, reads, line, rows in (("which job took the longest", longest, 'Job of the line with the highest Ended − Started on "Jobs"', (("j1", "8:25"),)), ("how long did the jobs take in all", whole, 'the total of Ended − Started on "Jobs"', (("17:05",),))):
        _said, listed, _transport = _asked_of_times(question, reads, {}, rows=JOBS, loading=began, name="Jobs")
        assert listed.get(line) == rows, (question, list(listed.items())[:4])
        said, unread, _transport = _asked_of_times(question, reads, {}, rows=JOBS, loading=lambda *a: {}, name="Jobs")
        assert unread and not any("Ended − Started" in held for held in (*unread, *said.listed_read_as)), (question, list(unread)[:4])
    _use_fake_reader()
    transport = FakeTransport(began)
    [table] = _with_transport(transport, lambda: prepare(_workbook(JOBS, name="Jobs"))).catalog.tables
    assert (table.columns[-1].name, table.columns[-1].times, table.texts[-1]) == ("Ended − Started", IN_HOURS, ["8:25", None, "7:55", "0:45"]), (table.columns[-1], table.texts[-1])
    assert sum("c01_since" in body["questions"] for body in transport.bodies) == 1, "asked once a workbook"


LAUNCHES = [["Ship", "Launched", "Built", "Retired"],
            ["Alba", "2011-03-02", 2010, "2019-05-01"], ["Bold", "2011-08-19", 2010, "2020-08-19"], ["Crow", "2012-01-05", 2009, "2015-01-10"], ["Dart", "2013-06-30", 2012, "2021-07-04"],
            ["Esk", "2013-07-01", 2011, "2016-07-01"], ["Finch", "2013-12-31", 2012, "2023-12-30"]]


def test_a_stretch_of_a_year_is_read_by_its_halves_and_its_months() -> None:
    """"The second half of 2012" counted 23 of 13, "the second half of the year" 1 of 6, "from the start of June 1794 to the
    end of that year" every June (the generated sweep, 2026-12-25): the reading call asks for a run by its two months. The
    clock call reads the halves and quarters a question names and the month a stretch begins and ends with, of the year the
    question states or of any year where it states none. Contrastive: none likelier leaves the reading as it was; a run
    of one month is that month, and one of twelve no condition. Negative: a question that writes a day is asked no
    stretch."""
    from engine.program.closed import STRETCH_FIRST, STRETCH_LAST, YEAR_PART, clock_fields, clock_record, stretch_scores
    from engine.program.words import read_question
    catalog = _catalog(LAUNCHES, name="Ships")
    record = lambda text: clock_record(text, catalog, read_question(text, catalog, Decoder(catalog), late=True).scores)     # noqa: E731
    _state, questions, named = record("how many were launched in the second half of the year")
    assert questions[YEAR_PART]["criteria"]["h20"] == "the second half" and named[YEAR_PART]["h20"] == "m07-12" and named[YEAR_PART]["q10"] == "m01-03" and named[STRETCH_FIRST]["m070"] == "m07"
    _state, questions, named = record("how many were launched in the second half of 2013")
    assert questions[YEAR_PART]["criteria"]["h20"] == "the second half of 2013" and named[YEAR_PART]["h20"] == "2013-07-01..2013-12-31" and named[STRETCH_LAST]["m120"] == "2013-12"
    assert YEAR_PART not in record("how many were launched on 2013-07-01")[1]
    read = lambda **held: {name: round(score, 4) for name, score in stretch_scores({}, {field: {**options, NONE: 0.05} for field, options in held.items()}).items()}     # noqa: E731
    nine, eight = (round(W * (math.log(share) - math.log(0.05)), 4) for share in (0.9, 0.8))
    assert read(year_part={"m07-12": 0.9, "m01-06": 0.01}) == {"period:m07-12": nine}
    assert read(stretch_first={"2013-06": 0.9}, stretch_last={"2013-12": 0.8}) == {"period:2013-06-01..2013-12-31": eight}, "the smaller of the two"
    assert read(stretch_first={"m11": 0.9}, stretch_last={"m02": 0.9}) == {"period:m11-02": nine}, "over the new year"
    for first, last in (("m07", "m07"), ("m01", "m12"), ("2013-12", "2013-06"), ("2013-06", "2013-06")):
        assert read(stretch_first={first: 0.9}, stretch_last={last: 0.9}) == {}, (first, last)
    assert stretch_scores({"x": 1.0}, {YEAR_PART: {"m07-12": 0.05, NONE: 0.9}, STRETCH_FIRST: {"m07": 0.05, NONE: 0.9}, STRETCH_LAST: {"m12": 0.9, NONE: 0.05}}) == {"x": 1.0}
    assert clock_fields({YEAR_PART: {"h20": 0.9, NONE: 0.1}}, named) == {YEAR_PART: {"2013-07-01..2013-12-31": 0.9, NONE: 0.1}}
    count = {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "Launched"}
    _said, listed, _transport = _asked_of_times("how many were launched in the second half of the year", count, {YEAR_PART: _said_so("h20")}, LAUNCHES, lambda *a: {}, "Ships")
    assert next(iter(listed.items())) == ('the number of lines on "Ships" where Launched falls in July to December', ((3,),))
    _said, listed, _transport = _asked_of_times("how many were launched in the second half of 2013", count, {YEAR_PART: _said_so("h20")}, LAUNCHES, lambda *a: {}, "Ships")
    assert next(iter(listed.items())) == ('the number of lines on "Ships" where Launched falls in 2013-07-01..2013-12-31', ((2,),))


APRIL_TO_MARCH = [["Van sales April 2025 to March 2026"], ["Day", "Van", "Amount"],
                  ["2025-04-03", "ash", 10.0], ["2025-05-17", "bay", 20.0], ["2025-06-30", "ash", 40.0], ["2025-08-09", "bay", 80.0], ["2025-10-21", "ash", 160.0],
                  ["2026-01-05", "bay", 320.0], ["2026-02-11", "ash", 640.0], ["2026-03-28", "bay", 1280.0]]


def test_a_half_or_a_quarter_is_one_of_the_year_the_sheet_keeps() -> None:
    """"Sales in the first quarter" of a sheet of the sales from April 2025 to March 2026 were January to March's (a made-up
    sheet, 2026-12-25). A sheet whose days run over most of a year begun in another month than January keeps a year of its
    own: its halves and quarters are offered beside the calendar's, each by its months, and the state shows the sheet's
    title and days. Contrastive: of a sheet that keeps the calendar's year the call is, word for word, the one it was, and
    a year the question states is the calendar's, still offered beside the sheet's own. Negative: ten months of days, and
    days of several years, show no year of the sheet's own, and a question that writes a day is asked no half and shown no
    sheet."""
    from engine.program.closed import OWN_YEAR_ASKED, STRETCH_FIRST, STRETCH_LAST, YEAR_PART, YEAR_PART_QUESTION, clock_record
    from engine.program.words import read_question

    def record(text, rows, name="Vans"):
        catalog = _catalog(rows, name=name)
        return clock_record(text, catalog, read_question(text, catalog, Decoder(catalog), late=True).scores)
    question = "total sales in the first quarter"
    state, questions, named = record(question, APRIL_TO_MARCH)
    asked, periods = questions[YEAR_PART]["criteria"], named[YEAR_PART]
    assert state == {"question": question, "sheets": [{"tab": "Vans", "title": "Van sales April 2025 to March 2026", "days": "Day: 2025-04-03 to 2026-03-28"}]}, state
    assert questions[YEAR_PART]["instructions"] == YEAR_PART_QUESTION + OWN_YEAR_ASKED
    own = {asked[option]: periods[option] for option in asked if option.endswith("y0")}
    assert own == {"the first half of the sheet's own year, April 2025 to September 2025": "2025-04-01..2025-09-30", "the second half of the sheet's own year, October 2025 to March 2026": "2025-10-01..2026-03-31",
                   "the first quarter of the sheet's own year, April 2025 to June 2025": "2025-04-01..2025-06-30", "the second quarter of the sheet's own year, July 2025 to September 2025": "2025-07-01..2025-09-30",
                   "the third quarter of the sheet's own year, October 2025 to December 2025": "2025-10-01..2025-12-31", "the last quarter of the sheet's own year, January 2026 to March 2026": "2026-01-01..2026-03-31"}, own
    assert asked["q10"] == "the first quarter of the calendar year" and periods["q10"] == "m01-03"
    total = {"form": "agg", "aggregate": "sum", "answer_type": "sum", "filter": "Day", "measure": "Amount"}
    for option, line, figure in (("q1y0", "2025-04-01..2025-06-30", 70.0), ("h2y0", "2025-10-01..2026-03-31", 2400.0), ("q10", "January to March", 2240.0)):
        _said, listed, _transport = _asked_of_times(question, total, {YEAR_PART: _said_so(option)}, APRIL_TO_MARCH, lambda *a: {}, "Vans")
        assert next(iter(listed.items())) == (f'the total of Amount on "Vans" where Day falls in {line}', ((figure,),)), (option, list(listed.items())[:3])
    # a sheet of the calendar's year, and a year the question states
    calendar_year = [APRIL_TO_MARCH[1], *[[f"2025-{month:02d}-11", "ash", 7.0 * month] for month in range(1, 13)]]
    state, questions, named = record(question, calendar_year)
    assert state == {"question": question} and questions[YEAR_PART]["instructions"] == YEAR_PART_QUESTION, state
    assert questions[YEAR_PART]["criteria"] == {"h10": "the first half", "h20": "the second half", "q10": "the first quarter", "q20": "the second quarter", "q30": "the third quarter", "q40": "the last quarter",
                                                NONE: "no half and no quarter of a year"}, questions[YEAR_PART]["criteria"]
    asked = record("total sales in the first quarter of 2025", APRIL_TO_MARCH)[1][YEAR_PART]["criteria"]
    assert asked["q10"] == "the first quarter of 2025" and "April 2025 to June 2025" in asked["q1y0"], asked
    # the months the days run over: eleven at the least, and of one year of twelve
    days = lambda first, months: [APRIL_TO_MARCH[1], *[[f"{first[0] + (first[1] + at - 1) // 12}-{(first[1] + at - 1) % 12 + 1:02d}-11", "ash", 7.0 * at] for at in range(months)]]     # noqa: E731
    for rows, held in ((days((2025, 4), 11), True), (days((2025, 9), 12), True), (days((2025, 4), 10), False), (days((2025, 4), 13), False), (days((2025, 1), 12), False)):
        state, questions, _named = record(question, rows)
        assert ("sheets" in state, "q1y0" in questions[YEAR_PART]["criteria"]) == (held, held), (rows[1][0], rows[-1][0], state)
    state, questions, _named = record("total sales on 2025-06-30", APRIL_TO_MARCH)
    assert state == {"question": "total sales on 2025-06-30"} and not {YEAR_PART, STRETCH_FIRST, STRETCH_LAST} & set(questions), (state, sorted(questions))


A_COLUMN_A_MONTH = [["Seller", "Region", "Jan", "Feb", "Mar", "Apr", "May", "Jun"],
                    ["Ash", "North", 90.0, 11.0, 12.0, 13.0, 14.0, 95.0], ["Bay", "South", 15.0, 16.0, 31.0, 32.0, 33.0, 17.0], ["Cove", "North", 18.0, 61.0, 19.0, 21.0, 22.0, 23.0],
                    ["Dell", "South", 24.0, 25.0, 26.0, 27.0, 28.0, 29.0]]


def test_a_stretch_of_a_sheets_columns_is_taken_together() -> None:
    """"Who sold the most in the first quarter" of a sheet with a column a month was answered with the total of all six months
    (the Fable review, 2026-12-25): the measure question asks which one column a figure is in, and says none. The clock
    call asks which column the stretch begins with and which it ends with, over columns of figures that stand next to one
    another, months, years or weekdays, and the columns between them are taken together. Contrastive: one column, all of
    them, ends the wrong way round or of two sheets, and none likelier leave the reading as it was. Negative: three such
    columns, a run a column of words breaks, a row's total and a sheet laid out by its columns are asked of nothing."""
    from engine.program.closed import COLUMNS_FIRST, COLUMNS_LAST, COLUMNS_LEAST, COLUMNS_MOST, clock_fields, clock_record, stretch_scores
    from engine.program.words import read_question
    from engine.sheet.arranged import BY_COLUMN, arranged

    def record(text, catalog):
        return clock_record(text, catalog, read_question(text, catalog, Decoder(catalog), late=True).scores)
    question = "who sold the most from March to May"
    state, questions, named = record(question, _catalog(A_COLUMN_A_MONTH, name="Sales"))
    assert state == {"question": question} and set(questions) == {COLUMNS_FIRST, COLUMNS_LAST}, (state, sorted(questions))
    heads = ["Jan", "Feb", "Mar", "Apr", "May", "Jun"]
    for field, end in ((COLUMNS_FIRST, "begins with"), (COLUMNS_LAST, "ends with")):
        assert [text for option, text in questions[field]["criteria"].items() if option != NONE] == heads and f"Choose the column that stretch {end}." in questions[field]["instructions"], questions[field]

    def read(first, last, named=named, sure=0.9):
        """The reading with the stretch from one column to another, by their options, its end held at ``sure``."""
        ends = {COLUMNS_FIRST: {first: 0.9, NONE: 0.05}, COLUMNS_LAST: {last: sure, NONE: 0.05}}
        return {name: round(score, 4) for name, score in stretch_scores({}, clock_fields(ends, named)).items()}
    nine, eight = (round(W * (math.log(share) - math.log(0.05)), 4) for share in (0.9, 0.8))
    assert read("b02", "b04") == {"peers:t0=4,5,6": nine} and read("b02", "b04", sure=0.8) == {"peers:t0=4,5,6": eight}, "the less sure of the two"
    assert read("b00", "b04") == {"peers:t0=2,3,4,5,6": nine}
    for first, last, sure in (("b02", "b02", 0.9), ("b00", "b05", 0.9), ("b04", "b02", 0.9), ("b02", "b04", 0.04)):
        assert read(first, last, sure=sure) == {}, (first, last, sure, read(first, last, sure=sure))
    stretch = lambda first, last: {field: (lambda asked, end=end: {_option(asked, end): 0.9, NONE: 0.05}) for field, end in ((COLUMNS_FIRST, first), (COLUMNS_LAST, last))}     # noqa: E731
    most = {"form": "rank", "aggregate": "sum", "answer_type": "name", "entity": "Seller", "key": "Seller", "shown": "Seller", "direction": "highest"}
    _said, listed, _transport = _asked_of_times(question, most, stretch("Mar", "May"), A_COLUMN_A_MONTH, lambda *a: {}, "Sales")
    assert next(iter(listed.items())) == ('the Seller with the highest total of Mar plus Apr plus May on "Sales"', (("Bay", 96.0),)), list(listed.items())[:3]
    for more in ({}, stretch("Jan", "Jun")):
        _said, listed, _transport = _asked_of_times(question, most, more, A_COLUMN_A_MONTH, lambda *a: {}, "Sales")
        assert next(iter(listed.items())) == ('the Seller with the highest total of Jan to Jun added across on "Sales"', (("Ash", 235.0),)), list(listed.items())[:3]
        assert not [line for line in listed if "Mar plus Apr" in line], [line for line in listed if "Mar plus Apr" in line][:3]
    # which columns are asked of
    sold = lambda heads, words=(): [["Seller", *heads], *[[name, *[words[at % 2] if words and head == "Note" else 11.0 + 7 * at * (place + 1) % 53 for place, head in enumerate(heads)]] for at, name in enumerate(("Ash", "Bay", "Cove", "Dell", "Elm"))]]     # noqa: E731
    offered = lambda *sheets: [text for option, text in record("the most over the last three", _catalog(sheets[0], name="One", more=[{"name": "Two", "rows": rows} for rows in sheets[1:]]))[1].get(COLUMNS_FIRST, {"criteria": {}})["criteria"].items() if option != NONE]     # noqa: E731
    days, years = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], [2019.0, 2020.0, 2021.0, 2022.0]
    assert offered(sold(days)) == days and offered(sold(years)) == ["2019", "2020", "2021", "2022"] and len(years) == COLUMNS_LEAST, (offered(sold(days)), offered(sold(years)))
    assert offered(sold(heads[:3])) == [] and offered(sold(["Jan", "Feb", "Note", "Mar", "Apr"], ("dry", "wet"))) == []
    totals = [[*row, "Total" if at == 0 else sum(row[1:])] for at, row in enumerate(sold(heads[:4]))]
    assert offered(totals) == heads[:4], offered(totals)
    assert len(offered(sold([f"W{at}" for at in range(1, 70)]))) == COLUMNS_MOST
    assert offered(sold(heads), sold(heads)) == heads, "sheets of one set of headers hold one run"
    assert offered(sold(heads[:4]), sold(days[:4])) == [f"{head} (One)" for head in heads[:4]] + [f"{head} (Two)" for head in days[:4]]
    two = record(question, _catalog(sold(heads[:4]), name="One", more=[{"name": "Two", "rows": sold(days[:4])}]))[2]
    assert read("b00", "b02", two) == {"peers:t0=1,2,3": nine} and read("b01", "b06", two) == {}, "one sheet's first and another's last are no stretch"
    book = _workbook(A_COLUMN_A_MONTH, name="Sales")
    _payload, turned, layouts = arranged(compile_workbook(book), book, compile_workbook)[BY_COLUMN]
    [table] = Catalog.from_model(turned, arranged_from=1, layouts=layouts).tables
    assert [column.name for column in table.columns][1:] == ["Ash", "Bay", "Cove", "Dell"] and len(index_of(table).number_columns) >= COLUMNS_LEAST, "a line a month, a column a seller"
    assert record(question, Catalog([table]))[1] == {}, record(question, Catalog([table]))[1]


def test_how_long_lies_between_two_dates_is_asked_of_the_question() -> None:
    """"How many years old was the bridge when it was listed" was answered with a year and "how many days after the Michigan
    race is the one at Bristol" with miles (the generated sweep, 2026-12-25). The clock call asks whether a question turns on
    how long it was from one date of a row to another, of a workbook whose lines hold two, and whether on the time between
    two rows' dates, of one that holds days; what it reads joins the kinds list's reading alone, and the unit a stated
    number is of joins both. Contrastive: with none read, no list holds such a length. Negative: a workbook of one date a
    line is not asked of lengths."""
    from engine.program.closed import KINDS_CLOCK, ROW_LENGTH, ROWS_APART, clock_record, clock_scores
    from engine.program.names import SLOT_APART
    from engine.program.words import read_question
    aged = {"form": "agg", "aggregate": "sum", "answer_type": "sum", "measure": "Retired", "filter": "Ship", "value": "Ship = 'Alba'"}
    question, line = "how many years after it was built was the Alba retired", 'the total of the years from Built to Retired on "Ships" where Ship is "Alba"'
    asks = lambda more: _asked_of_times(question, aged, more, LAUNCHES, lambda *a: {}, "Ships")     # noqa: E731
    said, listed, transport = asks({ROW_LENGTH: _said_so("l00")})
    assert said.kinds_asked and listed.get(line) == ((9.0,),) and list(listed).index(line) < 4 and line not in said.late_read_as, _late_lines(said)[:4]
    said, listed, _transport = asks({})
    assert not any(" from Built to " in line for line in listed)
    later, both = "how many days after the Dart was the Esk launched", {"value_set": lambda asked: {_option(asked, "Ship = 'Dart' and Ship = 'Esk'"): 0.9, NONE: 0.05}}
    _said, listed, _transport = _asked_of_times(later, {"form": "calc", "filter": "Ship", "value": [("Ship = 'Dart'", 0.45), ("Ship = 'Esk'", 0.45)], "answer_type": "number"}, {ROWS_APART: _said_so("y00"), **both}, LAUNCHES, lambda *a: {}, "Ships")
    apart = 'the number of days from Launched where Ship is "Dart" to Launched where Ship is "Esk" on "Ships"'
    assert listed.get(apart) == ((1,),) and list(listed).index(apart) < 4, _late_lines(_said)[:6]
    count = {"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count"}
    said, listed, transport = _asked_of_times("how many sailed for more than 8 years", count, {ROW_LENGTH: _said_so("l01"), "timed_0": _said_so("years"), **_compared({"8": OVER})}, LAUNCHES, lambda *a: {}, "Ships")
    assert listed.get('the number of lines on "Ships" where Retired is more than 8 years after Launched') == ((4,),), "Alba, Bold, Dart (8 years and 4 days) and Finch: %s" % _late_lines(said)[:6]
    [clock] = [body for body in transport.bodies if "timed_0" in body["questions"]]
    assert set(clock["questions"]["timed_0"]["criteria"]) == {"days", "weeks", "months", "years", NONE} and "columns" not in json.loads(clock["input"][len("STATE:\n"):])
    assert {ROW_LENGTH, ROWS_APART} < KINDS_CLOCK and clock_scores({}, {ROW_LENGTH: {"l02": 0.9, NONE: 0.05}}).keys() == {coordinate(SLOT_APART, "ranked")}
    lone = _catalog([row[:2] for row in LAUNCHES])
    questions = clock_record("how many years after it was built", lone, read_question("how many years after it was built", lone, Decoder(lone), late=True).scores)[1]
    assert ROW_LENGTH not in questions and ROWS_APART in questions


def test_a_date_written_without_a_year_is_read_at_the_loading() -> None:
    """A season's races on "February 21", "March 30†" and "June 6" were texts, so none was before July and no month was the
    busiest (WikiTableQuestions csv/204-csv/508.csv, 2026-12-25). A column none of whose dates writes a year names days of a
    year it does not say ("--02-21"), its note's sign read past; in digits alone ("9/14") the API is asked once which
    comes first. A question's own month and year reaches such days in the year they stand in. Contrastive: beside a cell
    that writes its year one without stays the text it is, and a fraction is no date. Negative: no such day of any
    calendar ("June 31")."""
    from engine.program.closed import yearless_scores
    months = {"february": "o02", "march": "o03", "june": "o06", "august": "o08"}

    def rule(name, question, state):
        if name.startswith("c"):
            return {"date": 0.95} if "date" in question["criteria"] else {}     # the other loading calls ask of columns too
        if name == "order":
            assert "with no year" in question["instructions"]
            return {"month": 0.9}
        if name == "number":     # the "21" of "February 21" is a day, no year of 20xx
            return {"day": 0.9}
        word = question["instructions"].split('"')[1].casefold()
        return {months[word]: 0.9} if word in months else {NONE: 0.9}
    read = lambda cells: _with_transport(FakeTransport(rule), lambda: typed_dates(_catalog([["Date", "Km"], *([cell, 1.0 + at] for at, cell in enumerate(cells))])))     # noqa: E731
    assert read(["February 21", "March 30†", "June 6", "August 16"]) == {"February 21": "--02-21", "March 30†": "--03-30", "June 6": "--06-06", "August 16": "--08-16"}
    assert read(["February 21", "June 31", "February 29"]) == {"February 21": "--02-21", "February 29": "--02-29"}
    assert read(["February 21", "March 30, 2013", "June 6, 2013"]) == {"March 30, 2013": "2013-03-30", "June 6, 2013": "2013-06-06"}, "a year elsewhere in the column: which one is this?"
    assert read(["9/14", "3/8", "10/2"]) == {"9/14": "--09-14", "3/8": "--03-08", "10/2": "--10-02"} and read(["14/9", "8/3", "2/10"])["8/3"] == "--03-08", "the 14 says the day comes first"
    races = [["Date", "Race"], ["February 21", "Elm"], ["March 30†", "Mill"], ["June 6", "Stow"], ["August 16", "Gorse"]]
    _use_fake_reader()
    catalog = _with_transport(FakeTransport(rule), lambda: prepare(_workbook(races))).catalog
    assert catalog.tables[0].columns[0].no_year and catalog.tables[0].days[0] == ["2001-02-21", "2001-03-30", "2001-06-06", "2001-08-16"]
    moved = lambda name, held=catalog: yearless_scores({coordinate(SLOT_PERIOD, name): 2.0}, held)     # noqa: E731
    assert moved("0001-01-01..2012-06-30") == {"period:0001-01-01..2012-06-30": 2.0, "period:0001-01-01..2001-06-30": 2.0} and "period:2001-06" in moved("2012-06")
    assert moved("2012") == {"period:2012": 2.0} and moved("2012-07-01..2013-06-30") == {"period:2012-07-01..2013-06-30": 2.0}, "a year alone tells such days nothing, two no more"
    assert moved("2012-06", _catalog()) == {"period:2012-06": 2.0}, "days with a year"


def test_a_table_whose_columns_differ_says_each_columns_unit() -> None:
    """One sheet writes "GDP (billion USD)" beside "Population (millions)" and "Area (sq km)" in full. The loading asked one
    unit of the whole table, so GDP over people came to 88.27 dollars a head for 88,272.73 (2026-12-25). Such a table says
    that its columns differ (closed.SCALE_MIXED), one more call asks each number column of its own unit, and the ratio is
    served in full. Contrast: a table in one unit is asked nothing more. Negative: a table of one number column is offered no
    such answer, and a column whose unit ties has none."""
    from engine.program.closed import SCALE_MIXED, column_units, scale_record, table_scales, unit_record
    rows = [["Country", "GDP (billion USD)", "Population (millions)", "Area (sq km)"], ["Norway", 485.5, 5.5, 385207], ["Sweden", 593.3, 10.5, 450295], ["Poland", 811.2, 36.8, 312696]]
    catalog = Catalog.from_model(compile_workbook(_workbook(rows)))
    _state, questions, keys = scale_record(catalog)
    t = catalog.tables[0].id
    assert SCALE_MIXED in questions["s00"]["criteria"] and keys == {"s00": t}
    lone = scale_record(Catalog.from_model(compile_workbook(_workbook([row[:2] for row in rows]))))[1]
    assert SCALE_MIXED not in lone["s00"]["criteria"], "one number column cannot differ from itself"
    assert table_scales({"s00": {"g06": 0.2, SCALE_MIXED: 0.7, NONE: 0.1}}, keys) == {t: 0}
    state, apart, asked = unit_record(catalog, {"s00": {"g06": 0.2, SCALE_MIXED: 0.7}}, keys)
    assert state["tables"]["s00"]["number columns"] == {"GDP (billion USD)": ["485.5", "593.3", "811.2"], "Population (millions)": ["5.5", "10.5", "36.8"], "Area (sq km)": ["385207", "450295", "312696"]}
    assert list(asked.values()) == [(t, "gdp (billion usd)"), (t, "population (millions)"), (t, "area (sq km)")] and 'headed "GDP (billion USD)"' in apart["m00"]["instructions"]
    assert unit_record(catalog, {"s00": {"g03": 0.95, SCALE_MIXED: 0.02}}, keys) == ({"tables": {}}, {}, {}), "one unit: nothing more is asked"
    assert column_units({"m00": {"g09": 0.99}, "m01": {"g06": 0.98}, "m02": {"g06": 0.4, NONE: 0.4}}, asked) == {t: {"gdp (billion usd)": 9, "population (millions)": 6, "area (sq km)": 0}}
    _use_fake_reader()
    said = {"GDP": "g09", "Population": "g06"}
    def rule(name, question, state):
        if SCALE_MIXED in question["criteria"]:
            return {SCALE_MIXED: 0.9}
        if name.startswith("m") and "unit of magnitude are the figures of the column" in question["instructions"]:
            return next(({unit: 0.95} for word, unit in said.items() if f'headed "{word}' in question["instructions"]), {NONE: 0.95})
        return {}
    prepared = _with_transport(FakeTransport(rule), lambda: prepare(_workbook(rows)))
    table = prepared.catalog.tables[0]
    assert prepared.units == {table.id: {"gdp (billion usd)": 9, "population (millions)": 6, "area (sq km)": 0}} and prepared.powers == {0, 6, 9}, (prepared.units, prepared.powers)
    assert [table.scale_of(position) for position in range(1, 4)] == [9, 6, 0]
    one = _with_transport(FakeTransport(lambda name, question, state: {"g03": 0.9} if name.startswith("s") else {}), lambda: prepare(_workbook(rows)))
    assert one.units == {} and one.catalog.tables[0].scale_of(1) == 3


def test_figures_of_two_units_are_held_against_each_other_in_full_and_never_as_written() -> None:
    """"How many firms have a revenue above their net income?" over "Revenue ($bn)" and "Net income ($m)": as written 1.2
    is not above 130, so every firm was said to earn more than it sells, and "is every one of their figures above 3?" held
    billions and millions to one 3 (2026-12-25; units.holds_two_units, asked of each program before a list is made). Where
    the loading reads that the columns stand in two units no list holds one against the other as written: not two columns
    of a line, not a limit over both, not two totals, not a ranking of them. That left no answer to choose (the outside
    review, 2026-12-26): the one less the other, each in full, is held against 0 (units.in_full), of a line and of two
    totals, and "which is larger, revenue or net income" is the name of the one it says. Nor is such a sheet laid out by
    column, a line of billions above one of millions (answer.ArrangedWays). Contrastive: the same questions of two columns
    in one unit, and of a sheet whose columns are all read in one, are listed as they were, and it is laid out by column.
    Negative: each column's own bound stays on the lists, both of them in one program too; a limit over both and a ranking
    of three have no place in full either."""
    from engine.program.closed import SCALE_MIXED
    rows = [["Company", "Revenue ($bn)", "Cost ($bn)", "Net income ($m)"], ["Acme", 1.2, 0.9, 130.0], ["Birch", 4.5, 4.9, 90.0], ["Cedar", 2.2, 2.6, 310.0], ["Dale", 7.1, 5.5, 20.0], ["Elm", 3.3, 3.1, 75.0]]
    _use_fake_reader()

    def loaded(income):
        def rule(name, question, state):
            if SCALE_MIXED in question["criteria"]:
                return {SCALE_MIXED: 0.9}
            if name.startswith("m") and "unit of magnitude are the figures of the column" in question["instructions"]:
                return {income if "Net income" in question["instructions"] else "g09": 0.95}
            return {}
        return _with_transport(FakeTransport(rule), lambda: prepare(_workbook(rows, name="Firms")))

    two, one = loaded("g06"), loaded("g09")
    assert [list(prepared.arranged) for prepared in (two, one)] == [[], ["by column"]], "a line of billions above one of millions"
    two, one = _as_it_lies(two), _as_it_lies(one)
    assert [two.catalog.tables[0].scale_of(at) for at in (1, 2, 3)] == [9, 9, 6] and one.catalog.tables[0].scale_of(3) == 9
    counted = {"form": "agg", "answer_type": "count", "aggregate": "count", "comparison": ">"}
    held_to_three = {"limit": lambda question: {"q00": 0.9}, "compared_0": lambda question: {"c00": 0.95}}

    def lists(prepared, question, wanted, more=None):
        said = _with_transport(FakeTransport(_counting_rule(wanted, more)), lambda: answer(question, prepared, RequestTables(prepared.catalog)))
        return {*said.listed_read_as, *said.late_read_as, *said.kinds_read_as}

    def asked(prepared, other):
        """What the lists hold of Revenue beside the other column: compared on a line, held to one limit, in total."""
        both = [("Revenue", 0.5), (other, 0.4)]
        columns = {f"in_{at:02d}": lambda question: {"y" if "Revenue" in question["instructions"] or other in question["instructions"] else NONE: 0.95} for at in range(3)}
        return (lists(prepared, f"how many firms have a revenue above their {other.lower()}", {**counted, "filter": both}),
                lists(prepared, f"how many firms have a revenue and a {other.lower()} above 3", {**counted, "filter": both}, {**held_to_three, **columns}),
                lists(prepared, f"is the total revenue above the total {other.lower()}", {"form": "check", "answer_type": "yes_no", "quantifier": "versus", "aggregate": "sum", "comparison": ">", "measure": both}))

    def told(header):
        return ({f'the number of lines on "Firms" where {a} is above {b}' for a, b in (("Revenue ($bn)", header), (header, "Revenue ($bn)"))},
                {f'the number of lines on "Firms" where each of Revenue ($bn) and {header} is above 3'},
                {f'whether the total of {a} on "Firms" is above the total of {b} on "Firms"' for a, b in (("Revenue ($bn)", header), (header, "Revenue ($bn)"))})

    for prepared, other, header in ((two, "Cost", "Cost ($bn)"), (one, "Net income", "Net income ($m)")):
        for held, lines in zip(asked(prepared, other), told(header)):
            assert lines <= held, (header, lines - held)
    compared, limited, totals = asked(two, "Net income")
    for held, lines in zip((compared, limited, totals), told("Net income ($m)")):
        assert held and not lines & held, lines & held
        assert not [line for line in held if "each of Revenue ($bn) and Net" in line or "above Net income" in line or "above Revenue" in line or "is above the total of" in line and "Net income" in line], held
    for a, b in (("Revenue ($bn)", "Net income ($m)"), ("Net income ($m)", "Revenue ($bn)")):
        assert f'the number of lines on "Firms" where {a} minus {b} with both written out in full is above 0' in compared, (a, b)
        assert f'whether the total of {a} on "Firms", minus the total of {b} on "Firms", with both written out in full is above 0' in totals, (a, b)
    for line in ("Revenue ($bn) is above 3", "Net income ($m) is above 3"):
        assert f'the number of lines on "Firms" where {line}' in limited, line
    assert any("Revenue ($bn) is above 3 and Net income ($m) is above 3" in line or "Net income ($m) is above 3 and Revenue ($bn) is above 3" in line for line in limited), "a bound of each"
    assert not [line for line in limited if "each of" in line and "Net income" in line], limited

    def ranked(prepared, *others):
        """{a line of the lists that ranks the columns ``others`` of all the firms: the one it names}."""
        named = lambda question: {"y" if any(other in question["instructions"] for other in others) else NONE: 0.9}     # noqa: E731
        reads = {"form": "rank", "entity": "peer", "direction": "highest", "answer_type": "name"}
        said = _with_transport(FakeTransport(_counting_rule(reads, {f"with_{at:02d}": named for at in range(3)})), lambda: answer(f"which is larger in total, {' or '.join(others)}", prepared, RequestTables(prepared.catalog)))
        return {line: rows[0][0] for lines, held in ((said.listed_read_as, said.listed_rows), (said.late_read_as, said.late_rows), (said.kinds_read_as, said.kinds_rows)) for line, rows in zip(lines, held)
                if " where " not in line and (line.startswith("which of ") and line.endswith(' is highest on "Firms"') or line.startswith("'Revenue ($bn)' if "))}
    in_full = "'Revenue ($bn)' if the total of Revenue ($bn) on \"Firms\", minus the total of Net income ($m) on \"Firms\", with both written out in full is above 0, 'Net income ($m)' if below"
    of_three = 'which of Revenue ($bn), Cost ($bn), Net income ($m) is highest on "Firms"'
    assert ranked(two, "Revenue", "Net income") == {in_full: "Revenue ($bn)"}, ranked(two, "Revenue", "Net income")
    assert ranked(two, "Revenue", "Cost") == {'which of Revenue ($bn), Cost ($bn) is highest on "Firms"': "Revenue ($bn)"} and ranked(two, "Revenue", "Cost", "Net income") == {}
    assert ranked(one, "Revenue", "Net income") == {'which of Revenue ($bn), Net income ($m) is highest on "Firms"': "Net income ($m)", of_three: "Net income ($m)"}


def test_a_figure_asked_of_the_top_group_stands_first_in_its_answer() -> None:
    """"The Year with the most lines" (2020, which had 3) and "the number of lines of the Year with the most lines" (3, of
    2020) run one query, and their rows were one answer: chosen at .50 and .45 they were served as one that is .95 sure,
    very likely correct, while the choice was torn between the year and the count (review, 2026-12-25). The figure stands
    first in the rows of the reading that asks for it, so they are two answers, each with its own probability and the other
    the runner-up (closed.asked_rows, execute.answer_order). Contrastive: two readings that give one answer, both of the
    group or both of its figure, still count together. Negative: no other program's rows are turned, a line's rank with its
    figure among them."""
    from engine.program.closed import asked_rows
    from engine.program.language import Rank
    from engine.program.names import AVG, ENTITY_GROUP, ENTITY_LINE, HIGHEST
    rows = [["Title", "Year", "Sales"], ["Elm", "2020", 3.0], ["Oak", "2020", 4.0], ["Ash", "2020", 2.5], ["Fir", "2019", 9.0], ["Yew", "2019", 8.5], ["Bay", "2021", 6.0]]
    _use_fake_reader()
    prepared = _as_it_lies(_with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(rows, name="Albums"))))
    wanted = {"form": {"rank": .6}, "entity": {"group": .6}, "direction": {"highest": .6}, "aggregate": {"count": .6}, "key": {"Year": .6}, "answer_type": {"count": .5, "name": .4}}

    def chosen(first: str, second: str):
        """What is served where the choice gives the reading ``first`` .50 and ``second`` .45, and the lines they were offered as."""
        offered = {}

        def rule(name, question, state):
            if name == "reading":
                lines = {line.split(" -> answer: ")[0]: (option, line.split(" -> answer: ")[1]) for option, line in question["criteria"].items() if " -> answer: " in line}
                offered.update({read: lines[read][1] for read in (first, second)})
                return {lines[first][0]: 0.50, lines[second][0]: 0.45}
            if name in wanted and all(_option(question, needle) for needle in wanted[name]):
                return {_option(question, needle): weight for needle, weight in wanted[name].items()}
            return {NONE: 0.9} if NONE in question["criteria"] else {}

        said = _with_transport(FakeTransport(rule), lambda: answer("which year had the most releases, and how many were they", prepared, RequestTables(prepared.catalog)))
        assert said.read_as == first and said.listed_read_as[said.pick] == first, (first, said.read_as)
        return said, offered

    top, figure = 'the Year with the most lines on "Albums"', 'the number of lines of the Year with the most lines on "Albums"'
    for first, second, told in ((top, figure, ("2020, 3", "3, 2020")), (figure, top, ("3, 2020", "2020, 3"))):
        said, offered = chosen(first, second)
        assert tuple(offered.values()) == told, offered
        assert said.mass == 0.50 and said.kind == "warned" and not said.sure and said.listed_read_as[said.runner_up] == second, (first, said.mass, said.kind, said.runner_up)
        assert said.listed_answers[said.pick] != said.listed_answers[said.runner_up] and said.listed_rows[said.pick] == said.listed_rows[said.runner_up] == (("2020", 3),), (first, said.rows)
    # contrastive: two readings of one answer, of the group and of its figure
    for first, second in (('the Title with the most lines on "Albums"', 'the Title with the fewest lines on "Albums"'),
                          ('the number of lines of the Year with the most lines on "Albums" where on the line "ash"', 'the number of lines of the Year with the most lines on "Albums" where on the line "elm"')):
        said, offered = chosen(first, second)
        assert len(set(offered.values())) == 1 and round(said.mass, 6) >= 0.95 and said.kind == "answered", (first, offered, said.mass, said.kind)
        assert said.listed_answers[said.listed_read_as.index(second)] == said.listed_answers[said.pick] != said.listed_answers[said.runner_up], (first, said.runner_up)
    # the rows each program's answer is told by
    catalog = prepared.catalog
    table = catalog.tables[0].id
    title, year, sales = (Col(table, at) for at in range(3))
    for function, measure in ((COUNT, None), (SUM, sales), (AVG, sales)):
        group = Rank(ENTITY_GROUP, table, HIGHEST, (), measure, key=year, function=function)
        for given in ([("2020", 3)], [("2019", 3), ("2020", 3)]):     # one at the top, and two tied there
            assert asked_rows(group, given, catalog) is given, (function, given)
            assert (turned := asked_rows(replace(group, figure=True), given, catalog)) == [[figure, key] for key, figure in given], (function, turned)
            assert answer_key(turned) != answer_key(given), (function, given)
    for other, given in ((Rank(ENTITY_LINE, table, HIGHEST, (), sales, (title, sales)), [("Fir", 9.0)]), (Rank(ENTITY_LINE, table, HIGHEST, (), sales, (sales, title)), [(9.0, "Fir")]),
                         (Agg(COUNT, None, table), [(6,)]), (Rank(ENTITY_GROUP, table, HIGHEST, (), None, count=2, key=year, function=COUNT), [("2020", 3), ("2019", 2)])):
        assert asked_rows(other, given, catalog) is given, other


ROOMS = [["Room", "Floor", "Length (m)", "Width (m)", "Rent", "Rooms served"], ["Kitchen", "Ground", 4.0, 3.0, 300.0, 5.0], ["Lounge", "Ground", 6.0, 5.0, 520.0, 2.0], ["Bedroom", "First", 6.5, 3.0, 410.0, 1.0],
         ["Study", "First", 3.5, 2.0, 190.0, 3.0], ["Hall", "Ground", 5.0, 2.5, 120.0, 6.0], ["Attic", "Top", 7.0, 4.0, 250.0, 4.0]]


def _worked(columns, formula, held=0.9):
    """The two calls of a figure no column holds: whether it is worked out from each column of ``columns``, and the formula."""
    def of(asked):
        return {"y": 0.95, NONE: 0.05} if any(f'"{header}"' in asked["instructions"] for header in columns) else {"y": 0.03, NONE: 0.95}

    def by(asked):
        wanted = next((option for option, text in asked["criteria"].items() if text == formula), None)
        return {wanted: held, NONE: round(1 - held, 6)} if wanted else {NONE: 0.95}
    return {**{f"from_{at:02d}": of for at in range(8)}, "formula": by}


def test_a_figure_no_column_holds_is_worked_out_by_the_formula_the_calls_read() -> None:
    """"What is the area of the kitchen", over a length and a width, was answered with their sum, 7 for 12, and "what is
    Hull's profit margin" with its costs over its revenue, 0.7 for 30% (made-up sheets, 2026-12-26): the reading reads the
    formula in letters and names no column the question does not. Where it reads one, a call beside the value-set call
    asks each number column whether the figure is worked out from it, a second one which formula over those it is, and the
    kinds list holds that figure of the lines kept. Contrastive: a question of one column makes neither call, and one whose
    columns the call leaves out makes no second. Negative: a formula that is none of those offered moves no list, and what
    the calls read moves neither the stock list nor the late list."""
    kitchen = {"form": "agg", "aggregate": "sum", "value": "'Kitchen'", "filter": "Room", "answer_type": "number"}

    def ask(question, reads, more):
        said, _listed, transport = _all_listed(question, ROOMS, _counting_rule(reads, more), name="Rooms")
        fields = [set(body["questions"]) for body in transport.bodies]
        calls = [next((at for at, asked in enumerate(fields) if name in asked), None) for name in ("filter", "from_00", "formula")]
        assert [at for at in calls if at is not None] == sorted(at for at in calls if at is not None), "each after the one it follows"
        shown = [json.loads(transport.bodies[at]["input"][len("STATE:\n"):]) for at in calls[1:] if at is not None]
        return said, dict(zip(said.kinds_read_as, said.kinds_rows)), shown
    sides, area = ("Length (m)", "Width (m)"), "Length (m) × Width (m)"
    question, line = "what is the area of the kitchen", 'the total of Length (m) times Width (m) on "Rooms" where Room is "Kitchen"'
    said, kinds, shown = ask(question, {**kitchen, "row_formula": "a × b"}, _worked(sides, area))
    assert kinds.get(line) == ((12.0,),), [held for held in kinds][:6]
    assert [column["column"] for column in shown[0]["columns"]] == ["Length (m)", "Width (m)", "Rent", "Rooms served"] and shown[0]["columns"][0]["examples"] == ["4", "6", "6.5"], shown[0]
    assert shown[1] == {"question": question, "columns": [{"column": "Length (m)", "examples": ["4", "6", "6.5"]}, {"column": "Width (m)", "examples": ["3", "5", "3"]}]}, shown[1]
    assert not [held for held in (*_served_list(said), *said.late_read_as) if "Length (m) times Width (m)" in held], "a figure of the kinds list"
    # a condition on it, and the line that has the most of it
    more = {**_worked(sides, area), **_compared({"20": OVER})}
    _said, kinds, _shown = ask("how many rooms are bigger than 20 square metres", {"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count", "row_formula": "a × b"}, more)
    assert kinds.get('the number of lines on "Rooms" where Length (m) times Width (m) is above 20') == ((2,),), [held for held in kinds if "times" in held][:6]
    # contrastive: the question surely reads no formula, or the first call names no two columns
    _alone, _kinds, shown = ask("what is the length of the kitchen", {**kitchen, "measure": "Length (m)"}, {**_worked(sides, area), "row_formula": lambda asked: {NONE: 0.97}})
    assert shown == []
    _alone, kinds, shown = ask(question, {**kitchen, "row_formula": "a × b"}, _worked(("Rent",), area))
    assert len(shown) == 1 and line not in kinds
    # negative: none of the formulas is it. Every list is the one it was without the calls, the stock and the late one always
    unread, _kinds, shown = ask(question, {**kitchen, "row_formula": "a × b"}, _worked(sides, area, held=0.05))
    assert len(shown) == 2 and (_served_list(unread), unread.late_read_as) == (_served_list(said), said.late_read_as) and line not in unread.kinds_read_as


def test_the_formulas_a_figure_can_be_are_written_over_the_columns_read() -> None:
    """The worked call asks each number column of the tables read likely, of one of two or more; tabs of one layout once.
    The formula call offers what two to four of those columns can make, in their own names, each once: a share only of a
    column written in percent where one is, or of any that can be a rate where none is, over 100 or as it is. The API takes
    at most 255 options with none among them: of more formulas those that leave out a column read surely are cut first.
    A formula read likelier than none stands on the coordinate that names it, and what the reading held against its
    columns is taken back. Negative: read below none, or of fewer than two columns, it says nothing."""
    from engine.program.closed import SAID_OPTIONS_MOST, WORKED_QUESTION, formula_record, worked_record, worked_scores
    from engine.program.language import RowArithmetic, worked_name

    def asked(catalog, formula=None, **said):
        question = "what is the area of the kitchen"
        record = reading_record(question, _stock_reading(question, catalog), catalog, None)
        fields = {slot: {option: held.get(name, 0.0) for option, name in record.options[slot].items()} for slot, held in said.items()}
        return worked_record(question, catalog, record, {**fields, "row_formula": {"o00": 0.9, NONE: 0.05} if formula is None else formula})
    rooms = _catalog(ROOMS, name="Rooms")
    state, questions, of = asked(rooms)
    heads = ["Length (m)", "Width (m)", "Rent", "Rooms served"]
    assert [column["column"] for column in state["columns"]] == heads and of == {f"from_{at:02d}": [("t0", at + 2)] for at in range(4)}, (state, of)
    assert questions == {f"from_{at:02d}": {"instructions": WORKED_QUESTION.format(header=head), "criteria": {"y": "yes", NONE: "no"}} for at, head in enumerate(heads)}
    for held in ({}, {"o00": 0.02, NONE: 0.96}, {NONE: 0.99}):
        assert asked(rooms, formula=held) == ({}, {}, {}), held
    for held in ({"o00": 0.45, NONE: 0.5}, {NONE: 0.92}):     # it asks of two columns: of more it is unsure, and a figure over three was read as none at 0.92 (2026-12-27)
        assert asked(rooms, formula=held)[1] == questions, held
    assert asked(_catalog([row[:3] for row in ROOMS])) == ({}, {}, {}), "one number column makes nothing with another"
    two = _catalog(ROOMS, name="North", more=[{"name": "South", "rows": ROOMS}])
    assert len(asked(two)[1]) == 4 and asked(two)[2]["from_00"] == [("t0", 2), ("t1", 2), ("f0", 3)], asked(two)[2]
    # the formulas over the columns read, in the sheet's own words
    read = lambda *held: {f"from_{at:02d}": {"y": share, NONE: 1 - share} for at, share in enumerate(held)}     # noqa: E731
    offer = lambda catalog, of, *held: formula_record("what is the area of the kitchen", catalog, read(*held), of)     # noqa: E731
    _state, question_of, measures = offer(rooms, of, 0.9, 0.8, 0.1, 0.0)
    said = question_of["formula"]["criteria"]
    texts = [text for option, text in said.items() if option != NONE]
    assert {"Length (m) × Width (m)", "Length (m) − Width (m)", "Width (m) ÷ Length (m)", "(Length (m) − Width (m)) ÷ Length (m)"} <= set(texts) and len(texts) == len(set(texts)), texts
    area = next(option for option, text in said.items() if text == "Length (m) × Width (m)")
    assert measures[area] == [RowArithmetic(Col("t0", 2), "*", Col("t0", 3))]
    assert offer(rooms, of, 0.9, 0.2, 0.1, 0.0) == ({}, {}, {}) == offer(rooms, of, 0.0, 0.0, 0.0, 0.0)
    billed = [["Order", "Amount", "Tax rate", "Weight"], ["A", 200.0, "8%", 30.0], ["B", 120.0, "19%", 12.5], ["C", 75.0, "7%", 60.0], ["D", 310.0, "0%", 45.0]]
    _state, question_of, _measures = offer(_catalog(billed), {f"from_{at:02d}": [("t0", at + 1)] for at in range(3)}, 0.9, 0.9, 0.9)
    shares = [text for text in question_of["formula"]["criteria"].values() if "÷ 100" in text or text.count("Tax rate") > 1 or "− Amount × Tax rate" in text]
    assert any("Amount × Tax rate" in text for text in shares) and not any("× Weight ÷ 100" in text for text in shares), ("a share is of the column written in percent", shares)
    # four columns, two of them rates: more formulas than one question may offer
    many = [["Line", "Price", "Off %", "Tax %", "Units"], ["a", 20.0, "10%", "5%", 3.0], ["b", 45.5, "15%", "20%", 7.0], ["c", 12.0, "25%", "8%", 11.0], ["d", 80.0, "40%", "12%", 2.0]]
    columns = {f"from_{at:02d}": [("t0", at + 1)] for at in range(4)}
    _state, question_of, measures = offer(_catalog(many), columns, 0.95, 0.95, 0.4, 0.95)
    offered = question_of["formula"]["criteria"]
    assert len(offered) <= SAID_OPTIONS_MOST + 1 and set(offered) == {*measures, NONE}, len(offered)
    assert any("Price" in text and "Off %" in text and "Units" in text for text in offered.values())
    # what the calls say on the reading
    measure = RowArithmetic(Col("t0", 2), "*", Col("t0", 3))
    scores = worked_scores({"measure:t0.2": -4.0, "measure:t0.4": -3.0, "form:agg": 2.0}, {"f000": [measure]}, {"f000": 0.8, NONE: 0.1})
    assert scores[worked_name(measure)] == round(W * (math.log(0.8) - math.log(0.1)), 4) and scores["measure:t0.2"] == 0.0 and scores["measure:t0.4"] == -3.0 and scores["form:agg"] == 2.0, scores
    assert worked_scores({"measure:t0.2": -4.0}, {"f000": [measure]}, {"f000": 0.1, NONE: 0.8}) == {"measure:t0.2": -4.0}, "read below none"


class _Silent(FakeTransport):
    """A fake API that leaves every call unanswered whose questions hold one named so, as it does when it fails."""

    def __init__(self, rule, silent):
        super().__init__(rule)
        self.silent, self.left = silent, 0

    def __call__(self, payload: bytes) -> dict:
        if any(name.startswith(self.silent) for name in json.loads(payload.decode("utf-8"))["questions"]):
            self.left += 1
            raise llm.LLMUnavailable("no answer from the API")
        return super().__call__(payload)


def test_a_follow_up_call_left_unanswered_loses_no_answer() -> None:
    """A question went unanswered where one of the calls that follow another failed, though the reading and the choice had
    been made (found by a test's writer, 2026-12-26). The calls that read one more form of a question (which columns a
    limit is held in, which figures are asked side by side, which columns are read together, which values a condition
    keeps, a figure's formula, which thing of a note) leave the answer the reading gives without them. Contrast: answered,
    each adds its form. Negative: the reading call itself left unanswered is an outage, and no answer is made up."""
    yes = lambda *heads: lambda asked: {"y": 0.9, NONE: 0.05} if any(f'"{head}"' in asked["instructions"] for head in heads) else {"y": 0.05, NONE: 0.9}     # noqa: E731
    kitchen = {"form": "agg", "aggregate": "sum", "value": "'Kitchen'", "filter": "Room", "answer_type": "number", "row_formula": "a × b"}
    worked = _worked(("Length (m)", "Width (m)"), "Length (m) × Width (m)")
    floors = {"form": "agg", "aggregate": "count", "filter": "Floor", "answer_type": "count"}
    for question, rows, reads, more, silent, form in (
            ("how many students scored above 80 in every subject", MARKS, {"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count"},
             {"limit": lambda asked: {NONE: 0.05, "q00": 0.9}, **{f"in_{at:02d}": yes("Maths", "English", "Art") for at in range(4)}, **_compared({"80": OVER})}, "in_", "each of Maths, English and Art is above 80"),
            ("show total quantity and revenue for each region", STALLS, {"form": "breakdown", "aggregate": "sum", "key": "Region", "answer_type": "number"},
             {"several": lambda asked: {"q00": 0.95, NONE: 0.03}, **_figures_asked({"Quantity": ("sum",), "Revenue": ("sum",)})}, "of_", "the total of Quantity and the total of Revenue for each Region"),
            ("which was the wettest month", RAINFALL, {"form": "rank", "entity": "peer", "direction": "highest", "answer_type": "name"}, {f"with_{at:02d}": yes(*RAINFALL[0][2:]) for at in range(9)}, "with_", "which of Jan to Jun is highest"),
            ("how many rooms are upstairs", ROOMS, floors, {f"v{at:03d}": yes("First", "Top") for at in range(3)}, "v0", 'Floor is "First" or "Top"'),
            ("what is the area of the kitchen", ROOMS, kitchen, worked, "from_", "Length (m) times Width (m)"),
            ("what is the area of the kitchen", ROOMS, kitchen, worked, "formula", "Length (m) times Width (m)")):
        _use_fake_reader()
        prepared = _as_it_lies(_with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(rows, name="Sheet"))))
        said, unread = {}, {name: way for name, way in more.items() if not name.startswith(silent)}
        for way, transport in (("answered", FakeTransport(_counting_rule(reads, more))), ("none", FakeTransport(_counting_rule(reads, unread))), ("failed", _Silent(_counting_rule(reads, more), silent))):
            said[way] = _with_transport(transport, lambda: answer(question, prepared, RequestTables(prepared.catalog)))
        holds = {way: any(form in line for line in _every_list(one)) for way, one in said.items()}
        assert transport.left >= 1 and holds == {"answered": True, "none": False, "failed": False}, (question, silent, transport.left, holds, [line for line in _every_list(said["answered"])][:6])
        assert said["failed"].rows and (said["failed"].rows, _every_list(said["failed"])) == (said["none"].rows, _every_list(said["none"])), (question, "as where the call names nothing")
    outage = _Silent(_counting_rule({"form": "agg"}), "form")
    try:
        _with_transport(outage, lambda: answer("what is the area of the kitchen", prepared, RequestTables(prepared.catalog)))
        raise AssertionError("the reading was made up")
    except llm.LLMUnavailable:
        assert outage.left >= 1


CASES_BY_YEAR = [["Case", "Officers", 2019.0, 2020.0, 2021.0], ["Elm", "Ann, Bo", 40.0, 12.0, 30.0], ["Oak", "Ann", 90.0, 41.0, 17.0], ["Fir", "Cy", 170.0, 66.0, 81.0], ["Ash", "Di, Ann", 55.0, 20.0, 38.0],
                 ["Yew", "Bo", 70.0, 9.0, 44.0], ["Box", "Ann, Cy", 30.0, 52.0, 25.0]]


def test_a_table_is_laid_out_anew_only_for_a_question_that_reads_it() -> None:
    """Loading a sheet laid each of its tables out every other way and compiled each: the pairs of accounts that 1,039
    users' cells list took 26 of the 41 seconds DataBench's 063_Influencers took to load, for questions none of which
    asks of two accounts together (2026-12-27). A way is laid out and compiled where a question first reads it, once
    for every later one. Contrastive: a question the sheet's own layout decides reads none, and one it does not decide
    none of those by the items its cells list. The tables' names, which the calls show, are the same whichever way is read
    first; and a stored workbook holds the ways read so far and makes the others where it is read. Negative: a way whose
    call the API leaves unanswered is not read, the sheet's own answer standing, and is made for the next question."""
    import engine.program.answer as path
    from engine.prepared import workbook_blob, workbook_from_blob
    compiled, real, groups = [], path.compile_workbook, path.groups_of
    nothing = FakeTransport(lambda *a: {})
    decided = _counting_rule({"form": "agg", "aggregate": "sum", "answer_type": "number"})
    asked = lambda question, prepared, rule: _with_transport(FakeTransport(rule), lambda: answer(question, prepared, RequestTables(prepared.catalog)))     # noqa: E731
    undecided = lambda name, question, state: {NONE: 0.6} if name == "reading" else decided(name, question, state)     # noqa: E731

    def noted(payload, *a, **k):
        compiled.append(sorted(tab.name for tab in payload.tabs))
        return real(payload, *a, **k)
    path.compile_workbook = noted
    try:
        _use_fake_reader()
        prepared = _with_transport(nothing, lambda: prepare(_workbook(CASES_BY_YEAR, name="Cases")))
        assert {tab for tabs in compiled for tab in tabs} == {"Cases"}, compiled
        compiled.clear()
        assert asked("what were all the days of 2019", prepared, decided).kind == ANSWERED and compiled == [], compiled
        path.groups_of = lambda *a: (_ for _ in ()).throw(llm.LLMUnavailable("down"))
        assert isinstance(asked("what were all the days of 2019", prepared, undecided), path.Answer)
        path.groups_of = groups
        compiled.clear()
        for _turn in range(2):
            assert asked("what were all the days of 2019", prepared, undecided).kind != ANSWERED
        assert compiled == [] and [table.id for table in prepared.arranged["by column"].catalog.tables] == ["a0"] and "a0" in prepared.catalog.by_id, (compiled, sorted(prepared.catalog.by_id))
        stored = workbook_from_blob(workbook_blob(prepared))
        first, second = ([(name, [table.id for table in _with_transport(nothing, lambda: held.arranged[name]).catalog.tables]) for name in names]     # noqa: B023
                         for held, names in ((stored, ("by column", "by change", "by item", "by pair")),
                                             (_with_transport(nothing, lambda: prepare(_workbook(CASES_BY_YEAR, name="Cases"))), ("by pair", "by item", "by change", "by column"))))
        assert first == [("by column", ["a0"]), ("by change", ["a1"]), ("by item", ["a2"]), ("by pair", ["a3"])] == second[::-1], (first, second)
        assert compiled.count(["Cases by column"]) == 1 and compiled.count(["Cases by pair of Officers"]) == 2, ("the stored one held the way read", compiled)
    finally:
        path.compile_workbook, path.groups_of = real, groups


def test_a_second_table_read_in_one_laid_out_sheet_has_a_number_of_its_own() -> None:
    """The tables laid out anew are numbered by their sheets, so that a way read first says nothing of the others' names. A
    sheet laid out holds one table; one read as two gives the second a number past every sheet's, and the next sheet
    keeps its own (of some 1,300 sheets laid out from the generated sweep's tables one was read as two, 2026-12-27)."""
    from engine.sheet.arranged import ARRANGED_SHEETS, ARRANGED_TABLES, LIST_WAYS, LISTS_MOST, MAIN_WAYS, WAYS, Layout
    shop = [["Shop", "Sold"], ["Elm", 5.0], ["Oak", 7.0], ["Fir", 9.0]]
    model = compile_workbook(_workbook([*shop, [], [], ["Rep", "Paid"], ["Ann", 50.0], ["Bo", 70.0], ["Cy", 20.0]], more=({"name": "Next", "rows": shop},)))
    assert [len(tab.tables) for tab in model.tabs] == [2, 1]
    layouts = {tab.name: Layout(tab.name, 0, tab.name, "by column") for tab in model.tabs}
    assert [table.id for table in Catalog.from_model(model, 3, layouts).tables] == ["a3", f"a{3 + ARRANGED_SHEETS}", "a4"]
    assert ARRANGED_SHEETS > ARRANGED_TABLES * (len(WAYS) + len(MAIN_WAYS)) + ARRANGED_TABLES * LISTS_MOST * (2 * len(LIST_WAYS) + 1), "more than every way's sheets together"


def test_the_times_call_reads_which_lines_are_data_once() -> None:
    """The call on a sheet's columns of days with their times looked each cell's line up among all of them: 8,000 lines
    of two such columns took 18 seconds of the loading, and four times as long at twice the lines (made-up tickets,
    2026-12-27). Whether a line is one of the data is read off the line. What the call shows is as it was: contrastive,
    the time of a total line the sheet prints is none of the column's."""
    from engine.program.closed import time_records

    class Lines(list):
        """The table's lines, which nothing looks one up among."""

        def __contains__(self, line):
            raise AssertionError("a line looked up among all of them")
    tickets = [["Ticket", "Opened at", "Closed at", "Cost"], ["a", "2024-03-01 08:15", "2024-03-01 10:40", 5.0], ["b", "2024-03-02 09:05", "2024-03-02 09:50", 7.0], ["c", "2024-03-04 11:20", "2024-03-05 08:00", 9.0],
               ["Total", "2024-03-09 23:59", None, 21.0]]
    catalog = _catalog(tickets, name="Tickets")
    [table] = [held for held in catalog.tables if held.kind == "table"]
    assert [line.role for line in table.table.printed] == ["total"] or not all(table.is_data), "the total is no line of the data"
    table.table.lines = Lines(table.table.lines)
    [(state, _questions, _of)] = time_records(catalog)
    opened = next(column for column in state["columns"].values() if column["header"] == "Opened at")
    assert opened["cells"][0].startswith("2024-03-01") and opened["highest"].startswith("2024-03-04"), opened


def test_a_sheet_laid_out_anew_is_read_again_only_where_its_groups_say_something():
    """A workbook's sheets laid out by the items of its lists were compiled whole a second time once their values were asked
    which of them stand for others: 755,000 cells of a survey twice (DataBench 057_Spain, 2026-12-27). Only the tab
    whose column holds such a value is compiled again, and what is served is what a second compile of everything gave;
    the lines of either are the ones laid out, never read again. Contrast: with no such value nothing is compiled again."""
    from engine import sheet
    from engine.sheet import compiler
    from engine.sheet.arranged import BY_ITEM, lines_known
    cases = [["Case", "Officers", "Cars", "Days"], ["Elm", "Ann, Bo", "Red, Blue", 40.0], ["Oak", "Ann", "Red", 90.0], ["Fir", "Cy", "Green, Red", 170.0], ["Ash", "Di, Ann", "Blue", 55.0],
             ["Yew", "Bo", "Green", 70.0], ["Box", "Ann, Cy", "Blue, Green", 30.0]]
    whole = [["Elm", "Everyone, Night", "Red, Blue", 80.0], ["Box", "Everyone, Night", "Blue", 60.0], ["Yew", "Everyone, Night", "Green", 75.0]]     # no cell of the table is "Everyone" alone
    _use_fake_reader()
    compiled, read = [], []
    held_compile, held_roles = sheet.compile_tab, compiler.read_roles

    def compile_tab(tab, *rest):
        compiled.append(tab.name)
        return held_compile(tab, *rest)

    def read_roles(grid, *level):
        read.append(grid.tab.name)
        return held_roles(grid, *level)
    for more, group in ((), None), (whole, "Everyone"):
        transport = FakeTransport(lambda key, _question, state: {"group": 0.97} if group and state.get("values", {}).get(key) == group else {})
        prepared = _with_transport(transport, lambda: prepare(_workbook([*cases, *more], name="Cases")))
        sheet.compile_tab, compiler.read_roles = compile_tab, read_roles
        del compiled[:], read[:]
        try:
            laid = _with_transport(transport, lambda: prepared.arranged[BY_ITEM])
        finally:
            sheet.compile_tab, compiler.read_roles = held_compile, held_roles
        tabs = ["Cases by item of Officers", "Cases by item of Cars"]
        assert compiled == [*tabs, *(tabs[:1] if group else [])] and not read, (compiled, read)
        payload, first, of = prepared.arranged._sheets[BY_ITEM]
        groups = {"Cases by item of Officers": {next(column.col for column in first.tabs[0].tables[0].columns if column.name == "Officers"): {"Everyone": 0.97}}} if group else {}
        once = compile_workbook(payload, groups=groups, **lines_known(of))
        served = {table.table.tab: table.table for table in laid.catalog.tables}
        assert [served[tab.name] for tab in once.tabs] == [tab.tables[0] for tab in once.tabs], group
        printed = [line.label for line in served[tabs[0]].printed]
        assert printed == [f"{case} Everyone {cars}" for case, _officers, cars, _days in more], (printed, [line.label for line in served[tabs[0]].lines])


def test_a_long_columns_names_written_many_ways_ask_a_few_questions() -> None:
    """A sheet of 35,000 lines of made-up customers, 2026-12-27: beside a column of first names, every last name is one
    more way the full names are written ("... Smith" beside Ann, Bo and Cy), and the loading asked of each: 1,800
    questions in a call that takes 1,000, then sixty calls about their lines, 346 s of loading and no answer. The ways are
    asked of all, GROUP_WAYS_MOST of them a call, those of the most values first. Contrastive: the fifty-one states' "AL
    Total Migration-US" are one way of writing and stay asked of, beside any number of others."""
    from engine.program.closed import GROUP_WAYS_MOST, group_line_records, group_records
    first = ("Ann", "Bo", "Cy", "Di", "Eve", "Flo")
    rows = [["First name", "Full name", "Spent"]] + [[name, f"{name} Family{at:02d}", 5.25 + at] for at in range(60) for name in first] + [["Ann", "Harbour", 3.5], ["Bo", "Quay", 4.5], ["Cy", "Stores", 6.5]]
    records = [record for record in group_records(_catalog(rows)) if record[3] == 2]
    assert [len(questions) for _state, questions, _tab, _col, _keys in records] == [GROUP_WAYS_MOST, GROUP_WAYS_MOST, 60 - 2 * GROUP_WAYS_MOST], "every one of the sixty last names"
    asked = [values for _state, questions, _tab, _col, keys in records for key, values in keys.items() if key in questions]
    assert all(len(values) == len(first) for values in asked) and len({value for values in asked for value in values}) == 360, "each question's answer is of all the names written so"
    assert all({"Harbour", "Quay", "Stores"} <= set(state["values"].values()) for state, *_rest in records), "each call shows what the plain values are"
    states = ("AL", "AK", "AZ", "AR", "CA", "CO")
    moved = [["State", "Name", "Moved"]] + [[state, f"{state} Total Migration", 900.5 + at] for at, state in enumerate(states)]
    moved += [[state, f"Zone {way:02d} {state}", 3.25 + at] for way in range(40) for at, state in enumerate(states[:3])]
    (_state, questions, _tab, _col, keys), *more = [record for record in group_records(_catalog(moved)) if record[3] == 2]
    assert len(questions) == GROUP_WAYS_MOST and more, "the states' first, the zones after them"
    assert tuple(f"{state} Total Migration" for state in states) in [tuple(sorted(values, key=lambda value: states.index(value[:2]))) for values in keys.values() if len(values) == len(states)]
    # and the lines of the values that stand for others are found in one reading of the table: the line asked of is the
    # one that holds the value and the fewest others so named, the first of those
    catalog = _catalog([["Region", "Place", "Sales"], ["All", "Total", 60.5], ["North", "Total", 20.25], ["South", "Total", 40.25], ["North", "Leeds", 12.5], ["North", "York", 7.75], ["South", "Bath", 40.25]])
    (state, _questions, _tab, keys), = group_line_records(catalog, {("Orders", 1): [("All",)], ("Orders", 2): [("Total",)]})
    assert keys == {"l00": (1, ("All",)), "l01": (2, ("Total",))}
    assert state["lines"] == {"l00": ["All", "Total", "60.5"], "l01": ["North", "Total", "20.25"]} and [line[1] for line in state["examples"]] == ["Leeds", "York", "Bath"]


def test_a_price_lists_line_is_kept_in_its_list_by_the_loading() -> None:
    """A postage list of eight weights, 2026-12-27: 3 kg costs in each of three zones what 1 kg and 2 kg cost together, and
    "how many weights are listed" was answered 7, its line left out as their total. The loading asks of it by its first
    figure, beside those of the lines it adds up as the sheet writes them, and keeps it. Contrastive: the API holding it
    their total, it stays one."""
    rows = [["Pack", "Pens", "Pads", "Rulers"]] + [[f"{size} boxes", 36.5 * size, 72.25 * size, 18.75 * size] for size in (1, 2, 3, 5, 10)]
    _use_fake_reader()
    transport = FakeTransport(_beside("3 boxes", "5 boxes"))
    held = _with_transport(transport, lambda: prepare(_workbook(rows, name="Packs")))
    table = held.catalog.tables[0].table
    assert [line.cells[0].value for line in table.lines] == [1.0, 2.0, 3.0, 5.0, 10.0] and not table.printed, ([line.cells[0].value for line in table.lines], table.printed)
    assert _tied_names(transport) == [["3 boxes"], ["5 boxes"]], "and, that line kept, of the one that adds it up with 2 boxes"
    said = next(question["instructions"] for body in transport.bodies for question in body["questions"].values() if set(question["criteria"]) == {"parts", "beside"})
    assert 'equals the sum of 2 lines of the list: "1 boxes" (72.25); "2 boxes" (144.5).' in said, said
    total = _with_transport(FakeTransport(_beside()), lambda: prepare(_workbook(rows, name="Packs"))).catalog.tables[0].table
    assert len(total.lines) == 4 and [line.cells[0].value for line in total.printed] == [3.0]


WEEK = [["Person", "Team", "Mon", "Tue", "Wed", "Thu", "Fri", "Contract", "Rate"], ["Ann", "Red", 8.0, 8.0, 8.0, 8.0, 10.0, 40.0, 25.0],
        ["Bo", "Red", 6.0, "", 6.0, "", 6.0, 20.0, 30.0], ["Cy", "Blue", 9.0, 9.0, 9.0, 9.0, 9.0, 40.0, 18.0], ["Di", "Blue", "", "", 7.0, 8.0, 8.0, 24.0, 22.0]]
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri")


def _together(how="total", columns=_DAYS, held_to=None, **more):
    """What the call of a line's columns together answers: which figure of them, which columns, and which one is the limit."""
    yes = lambda asked: {"y": 0.95, NONE: 0.05} if any(f'"{header}"' in asked["instructions"] for header in columns) else {"y": 0.03, NONE: 0.95}     # noqa: E731
    limit = lambda asked: {next((option for option, text in asked["criteria"].items() if text == held_to), NONE): 0.9}     # noqa: E731
    return {"comes_to": lambda asked: {how: 0.9, NONE: 0.08}, "held_to": limit, **{f"add_{at:02d}": yes for at in range(12)}, **more}


def test_what_several_columns_of_a_line_come_to_is_read_by_a_call_of_its_own():
    """"Who worked more than 40 hours this week", a column a day, was answered with a list of the days, and "who worked
    more than their contract hours" with everyone (made-up sheets, 2026-12-27): the reading names a comparison and no
    column it is on. A call beside the value-set call asks what is held to the limit, their total or their average, which
    columns come to it together, and whether another column of the line is the limit; its answer joins the kinds list's
    reading alone. It is asked where a comparison is read and either no number column is the filter's or the question
    states more than one limit, of the tables read likely, a table's own total column aside. Contrastive: "who worked more
    than 8 hours on Monday" names its column and asks nothing. Negative: read as neither, or of one column, it lists
    nothing, and the stock and the late list are the ones they were."""
    from engine.program.closed import ADDED_QUESTION, COMES_TO_QUESTION, HELD_TO_QUESTION, W, added_record, comes_to_scores
    listed_rows = lambda said: dict(zip(said.kinds_read_as, said.kinds_rows))     # noqa: E731
    count = {"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count"}

    def ask(question, reads, more):
        said, _listed, transport = _all_listed(question, WEEK, _counting_rule(reads, more), name="Week")
        asked = [body for body in transport.bodies if "comes_to" in body["questions"]]
        choices.append([(sent, offered) for sent, offered in _choice_bodies(transport)])
        return said, listed_rows(said), asked
    choices = []
    question, line = "how many people worked more than 40 hours this week", 'the number of lines on "Week" where the total of Mon to Fri is above 40'
    said, kinds, asked = ask(question, count, {**_together(), **_compared({"40": OVER})})
    assert kinds.get(line) == ((2,),), [held for held in kinds][:6]
    heads = [*_DAYS, "Contract", "Rate"]
    assert len(asked) == 1 and json.loads(asked[0]["input"][len("STATE:\n"):]) == {"question": question, "columns": heads}, asked[0]["input"]
    assert asked[0]["questions"]["comes_to"]["instructions"] == COMES_TO_QUESTION and asked[0]["questions"]["held_to"]["instructions"] == HELD_TO_QUESTION
    assert [asked[0]["questions"][f"add_{at:02d}"]["instructions"] for at in range(7)] == [ADDED_QUESTION.format(header=head) for head in heads]
    earlier = lambda lists: sorted(sent for sent, offered in lists if not any("the total of Mon to Fri" in text for text in offered))     # noqa: E731
    assert not [held for held in said.late_read_as if "the total of Mon to Fri" in held] and len(earlier(choices[0])) == len(choices[0]) - 1, "a condition of the kinds list"
    _said, kinds, _asked = ask("how many people average more than 8 hours a day", count, {**_together("average"), **_compared({"8": OVER})})
    assert kinds.get('the number of lines on "Week" where the average of Mon to Fri is above 8') == ((2,),), [held for held in kinds][:6]
    listing = {"form": "show", "shown": "Person", "comparison": ">", "answer_type": "name"}
    _said, kinds, _asked = ask("who worked more than their contract hours", listing, _together(held_to="Contract"))
    assert kinds.get('the different Person on "Week" where the total of Mon to Fri is above Contract') == (("Ann",), ("Cy",)), [held for held in kinds][:6]
    # contrastive: the reading names the column that the one limit is on, and nothing is asked; of two limits it is
    monday = {**count, "filter": "Mon"}
    _said, _kinds, asked = ask("how many people worked more than 8 hours on Monday", monday, _compared({"8": OVER}))
    assert not asked
    _said, _kinds, asked = ask("how many people worked more than 8 hours on Monday and more than 40 in the week", monday, {**_together(), **_compared({"8": OVER, "40": OVER})})
    assert len(asked) == 1
    # negative: neither their total nor their average, or one column alone
    for more in (_together(comes_to=lambda asked: {"total": 0.1, NONE: 0.85}), _together(columns=("Mon",))):
        _unread, kinds, asked = ask(question, count, {**more, **_compared({"40": OVER})})
        assert len(asked) == 1 and line not in kinds and earlier(choices[-1]) == sorted(sent for sent, _offered in choices[-1]) == earlier(choices[0]), "the stock list or the late list moved"
    # what is asked of: the likely tables, tabs of one layout once, and no column that adds up the others
    def record_of(catalog, stated=1, **said):
        asked = "who scored more than 200 in total"
        record = reading_record(asked, _stock_reading(asked, catalog), catalog, None)
        fields = {slot: {option: held.get(name, 0.0) for option, name in record.options[slot].items()} for slot, held in said.items()}
        return added_record(asked, catalog, record, fields, stated)
    above = {"comparison": {"comparison:>": 0.9}}
    marks = [["Student", "Math", "English", "Science", "Art", "Total"], ["Ada", 90.0, 80.0, 70.0, 55.0, 295.0], ["Bea", 60.0, 60.0, 60.0, 71.0, 251.0], ["Cal", 75.0, 65.0, 95.0, 40.0, 275.0], ["Dov", 40.0, 90.0, 80.0, 66.0, 276.0]]
    totalled = _catalog(marks, name="Marks")
    assert totalled.table("t0").columns[5].role == "row_total" and record_of(totalled, **above)[0]["columns"] == ["Math", "English", "Science", "Art"], record_of(totalled, **above)[0]
    assert record_of(totalled, **above, filter={"filter:t0.5": 0.8}) == ({}, {}, {}), "the sheet's own total is the column the limit is on"
    assert record_of(totalled) == ({}, {}, {}) == record_of(_catalog([row[:2] for row in marks]), **above), "no comparison, or one number column"
    assert record_of(_catalog([row[:4] for row in marks], name="May", more=[{"name": "June", "rows": [row[:4] for row in marks]}]), **above)[2]["add_00"] == [("t0", 1), ("t1", 1), ("f0", 2)]
    # what its answer says on the reading: the columns at the least sure one's odds, the limit's column no part of them
    named = {"add_00": [("t0", 2)], "add_01": [("t0", 3)], "add_02": [("t0", 4)], "col_02": [("t0", 4)]}
    odds = lambda yes, no: round(W * (math.log(yes) - math.log(no)), 4)     # noqa: E731
    fields = {"add_00": {"y": 0.9, NONE: 0.1}, "add_01": {"y": 0.7, NONE: 0.3}, "add_02": {"y": 0.8, NONE: 0.2}}
    rounded = lambda scores: {name: round(score, 4) for name, score in scores.items()}     # noqa: E731
    assert rounded(comes_to_scores({}, fields, named)) == {"added:t0=2,3,4": odds(0.7, 0.3)}
    assert rounded(comes_to_scores({}, {**fields, "held_to": {"col_02": 0.9, NONE: 0.1}}, named)) == {"added:t0=2,3": odds(0.7, 0.3), "held_to:t0.4": odds(0.9, 0.1)}
    assert comes_to_scores({"form:agg": 1.0}, {"add_00": {"y": 0.9, NONE: 0.1}, "add_01": {"y": 0.3, NONE: 0.7}, "held_to": {"col_02": 0.9, NONE: 0.1}}, named) == {"form:agg": 1.0}, "of one column nothing comes together"


def test_a_figure_is_worked_out_from_more_columns_than_a_formula_names():
    """"How much does Cy earn this week", five days' hours at an hourly rate, was answered 18, the rate, and "what is the
    stock of chairs worth", a price and a column a shop, with one shop's count (made-up sheets, 2026-12-27). Of more
    columns than a formula is written over, those are offered added together, with the one or two that stand apart. Each
    formula is offered once, in words and as the figure it is: two that said the same split the reading between them
    ("(Q1 + Q2 + Q3) ÷ Budget" beside "((Q1 + Q2 + Q3) + Q4) ÷ Budget"). Contrastive: the sum of all of them is still
    there. Negative: read as none, no list moves."""
    from engine.program.closed import _added_together, _formulas
    from engine.program.language import Across, RowArithmetic
    columns = [Col("t0", position) for position in (2, 3, 4, 5, 6, 8)]
    named = dict(zip(columns, (*_DAYS, "Rate")))
    offered = [*_added_together(columns, named)]
    said, week = dict(offered), Across(tuple(columns[:5]))
    assert said["(Mon + Tue + Wed + Thu + Fri) × Rate"] == RowArithmetic(week, "*", columns[5]) and said["Mon + Tue + Wed + Thu + Fri + Rate"] == Across(tuple(columns))
    every = [*_formulas(columns[:4], [named[column] for column in columns[:4]]), *offered]
    assert len(every) == len({text for text, _measure in every}) == len({measure for _text, measure in every}), [text for text, count in __import__("collections").Counter(text for text, _measure in every).items() if count > 1][:5]
    assert not [text for text, _measure in offered if ") + " in text and " × " not in text and " ÷ " not in text and " − " not in text], "one more added to several added together is all of them together"
    # over four columns, each as a person writes it, and what it is
    a, b, c, d = (Col("t0", position) for position in range(1, 5))
    four = dict(_formulas((a, b, c, d), ("Price", "Cost", "Units", "Fee")))
    left = RowArithmetic(RowArithmetic(a, "-", b, both=True), "*", c)
    for text, measure in {"(Price − Cost) × Units": left, "(Price − Cost) × Units − Fee": RowArithmetic(left, "-", d), "(Price − Cost) × Units + Fee": RowArithmetic(left, "+", d),
                          "(Price + Cost) × Units": RowArithmetic(Across((a, b)), "*", c), "(Price + Cost + Units) × Fee": RowArithmetic(Across((a, b, c)), "*", d),
                          "(Price + Cost + Units) ÷ Fee": RowArithmetic(Across((a, b, c)), "/", d), "(Price × Units) + (Cost × Fee)": RowArithmetic(RowArithmetic(a, "*", c), "+", RowArithmetic(b, "*", d)),
                          "(Cost × Fee) − (Price × Units)": RowArithmetic(RowArithmetic(b, "*", d), "-", RowArithmetic(a, "*", c))}.items():
        assert four.get(text) == measure, (text, four.get(text))
    # through the whole path
    pay, line = "(Mon + Tue + Wed + Thu + Fri) × Rate", 'the total of (Mon to Fri added across) times Rate on "Week" where Person is "Cy"'
    earns = {"form": "agg", "aggregate": "sum", "value": "'Cy'", "filter": "Person", "answer_type": "number"}
    said, _listed, _transport = _all_listed("how much does Cy earn this week", WEEK, _counting_rule(earns, _worked((*_DAYS, "Rate"), pay)), name="Week")
    kinds = dict(zip(said.kinds_read_as, said.kinds_rows))
    assert kinds.get(line) == ((810.0,),), [held for held in kinds][:6]
    unread, _listed, _transport = _all_listed("how much does Cy earn this week", WEEK, _counting_rule(earns, _worked((*_DAYS, "Rate"), pay, held=0.05)), name="Week")
    assert line not in unread.kinds_read_as and (_served_list(unread), unread.late_read_as) == (_served_list(said), said.late_read_as)


def test_a_list_of_more_than_six_named_values_is_kept_whole() -> None:
    """Made-up orders, 2026-12-27: "how much did Ann, Bo, Cy, Di, Ed, Fay and Gil sell all together" was answered 1,285 for
    2,955. The set question offered sets of six values at most, none of them is what the question names, and its answer
    was none; five of five such questions were wrong, the live engine's too. Where the count question holds four or more,
    the values read as likely are offered as longer sets, the likeliest seven and so on, and the reading says how many
    the list names (named:7), which is as many as the decoder keeps of a column. Contrast: under any other count, and for
    a value far less likely than the sixth, the question asked is the one it was. The cells hold full names, so the
    question writes none of them out."""
    from engine.program.execute import run
    from engine.program.language import Agg, Col, OneOf
    from engine.program.names import MANY_NAMED, SLOT_NAMED, SUM
    people = ["Ann", "Bo", "Cy", "Di", "Ed", "Fay", "Gil", "Hal", "Ida"]
    question = f"how much did {', '.join(people[:6])} and {people[6]} sell all together"
    people = [f"{person} Reed" for person in people]
    catalog = _catalog([["Rep", "Amount"], *[[person, 10.0 * (at + 1)] for at, person in enumerate(people)]])
    named = _stock_reading(question, catalog)
    record = reading_record(question, named, catalog)
    keys = [_option(record.questions["value"], f"'{person}'") for person in people]
    assert None not in keys, record.questions["value"]
    values = {**{key: 0.11 - at / 100 for at, key in enumerate(keys[:7])}, keys[7]: 0.006, NONE: 0.35}
    many, three = {"value": values, "value_count": {"kd": 0.99, NONE: 0.01}}, {"value": values, "value_count": {"kc": 0.9, "kd": 0.1}}
    longer, asked = value_set_question(record, many)
    before, few = value_set_question(record, three)
    assert before == value_set_question(record, {"value": values})[0] and len(before["criteria"]) == 2 ** 6 and len(few.names) == 6
    assert len(asked.names) == 7 and len(longer["criteria"]) == 2 ** 6 + 1 and dict(before["criteria"]).items() <= longer["criteria"].items()
    whole = next(option for option, text in longer["criteria"].items() if all(f"'{person}'" in text for person in people[:7]))
    fused = fused_reading(named, record, many, asked, {whole: 0.97, NONE: 0.01})
    scores = fused.reading.scores
    assert all(scores[f"value:t0.0={person.lower()}"] > 0 for person in people[:7]) and scores[coordinate(SLOT_NAMED, 7)] > 0
    six = fused_reading(named, record, many, asked, {next(option for option, text in longer["criteria"].items() if text.count(" and ") == 5): 0.97, NONE: 0.01})
    assert coordinate(SLOT_NAMED, 7) not in six.reading.scores
    table = catalog.tables[0]
    seven = Agg(SUM, Col(table.id, 1), table.id, (OneOf(Col(table.id, 0), tuple(person.lower() for person in people[:7])),))
    listed = [item.program for item in Decoder(catalog).decode(replace(fused.reading, scores={**scores, coordinate(SLOT_NAMED, MANY_NAMED): 9.0}), k=100).programs]
    assert seven in listed and float(run(seven, RequestTables(catalog)).rows[0][0]) == 280.0, listed[:3]


def test_a_list_a_question_writes_out_is_offered_beside_another_condition() -> None:
    """Made-up orders, 2026-12-27: of "which of orders 2101, 2103, 2104, 2107 and 2109 are still open" the value question's
    one choice went to the status, each number a thousandth, so the set question was asked of the status alone and every
    open order was listed. The values of one column the question writes out, three or more, are offered as one set, alone
    and beside the likeliest others, each worded as its option is. A paste of 40 codes has more of them than the value
    question offers (20 of a column), so they are read off the sheet's cells. Contrast: two written out, or a list every
    set of the likeliest six already holds, change nothing, and a value within a longer one that is written ("York" of
    "New York") is not written."""
    from engine.program.scoring import Reading
    from engine.program.semantics import written_whole
    catalog = _catalog([["Order no", "Status", "Amount"], *[[2101 + at, "Open" if at % 3 else "Shipped", 5.0 + at] for at in range(12)]])
    question = "which of orders 2101, 2103, 2104, 2107 and 2109 are still open"
    record = reading_record(question, _stock_reading(question, catalog), catalog)
    status, orders = _option(record.questions["value"], "Status = 'Open'"), [_option(record.questions["value"], f"Order no = '{number}'") for number in (2101, 2103, 2104, 2107, 2109)]
    assert status and None not in orders, record.questions["value"]
    values = {status: 0.94, NONE: 0.04, **{key: 0.0001 for key in orders}}
    asked_of, asked = value_set_question(record, {"value": values, "value_count": {"kd": 0.99}})
    held = [text for option, text in asked_of["criteria"].items() if option != NONE]
    listed = " and ".join(f"Order no = '{number}'" for number in (2101, 2103, 2104, 2107, 2109))
    assert held == ["Status = 'Open'", listed, f"Status = 'Open' and {listed}"], held
    assert len(asked.names) == 6 and asked.sets == ((0,), (1, 2, 3, 4, 5), (0, 1, 2, 3, 4, 5))
    two = "which of orders 2101 and 2103 are still open"
    assert not reading_record(two, _stock_reading(two, catalog), catalog).lists
    alike = {"value": {**dict.fromkeys(orders, 0.19), NONE: 0.05}}
    assert value_set_question(record, alike) == value_set_question(replace(record, lists=()), alike)
    codes = [f"{letters}-{number}" for letters in ("KX", "KY", "LX", "LY") for number in range(110, 130)]
    pasted = [codes[at] for at in range(1, 80, 2)]
    stock = _catalog([["SKU", "Stock"], *[[code, 3.0 + at] for at, code in enumerate(codes)]])
    question = "total stock for these:\n" + "\n".join(pasted)
    named = _stock_reading(question, stock)
    record = reading_record(question, named, stock)
    offered = {name for name in record.options["value"].values() if name.startswith("value:t0.0=")}
    assert len(offered) < 40 and [names for _text, names in record.lists[0]] == [(f"value:t0.0={code.lower()}",) for code in pasted]
    asked_of, asked = value_set_question(record, {"value": {NONE: 0.4}, "value_count": {"kd": 0.99}})
    whole = next(option for option, text in asked_of["criteria"].items() if text.count(" and ") == 39)
    scores = fused_reading(named, record, {"value": {NONE: 0.4}, "value_count": {"kd": 0.99}}, asked, {whole: 0.98, NONE: 0.01}).reading.scores
    asks = {coordinate("form", "agg"): 4.0, coordinate("aggregate", "sum"): 4.0, coordinate("measure", "t0.1"): 4.0, coordinate("filter", "t0.0"): 2.0}
    listed = Decoder(stock).enumerate(Reading({**scores, **asks}), k=20)[0]
    assert any(len(getattr(condition, "values", ())) == 40 for program in listed[:3] for condition in program.where), listed[:3]
    towns = {town.lower(): town for town in ("York", "New York", "Bath", "S", "Ed")}
    assert written_whole("flights to New York, Bath and Ed", towns, towns) == ["new york", "bath", "ed"]
    assert written_whole("a sick day in York; who has an S", towns, towns) == ["york", "s"] and written_whole("yorkshire", towns, towns) == []


def test_every_number_and_day_of_a_list_is_asked_about() -> None:
    """Made-up orders, 2026-12-27: "the total of orders 2101, 2103, ... and 2126" names ten numbers, and the compared call
    asked of the first eight; "on March 2, 5, 9, 11, 16, 20 and 23" was read of its four lowest numbers. As many are asked
    of as a question lists; the days stay within the options one question takes, and each of a longer list may hold less
    of the one choice than a tenth."""
    from engine.program.closed import DAY_OPTIONS_MOST, compared_record, composed_period_scores, written_record
    from engine.program.names import SLOT_NUMBER
    from engine.program.semantics import number_text
    numbers = [2201, 2203, 2204, 2207, 2209, 2212, 2215, 2218, 2220, 2226]
    asked = compared_record("the total of orders " + ", ".join(map(str, numbers)), {coordinate(SLOT_NUMBER, number_text(float(number))): 1.0 for number in numbers})[2]
    assert sorted(text for field, text in asked.items() if field != "compared_word") == sorted(map(str, numbers))
    catalog = _catalog([["Date", "Amount"], *[[f"2025-03-{day:02d}", 10.0 * day] for day in range(1, 29)]])
    question = "what did we take on March 2, 5, 9, 11, 16, 20 and 23"
    record = written_record(question, {}, catalog)
    days = {day: option for option, day in record.days.items()}
    assert {f"2025-03-{day:02d}" for day in (2, 5, 9, 11, 16, 20, 23)} <= set(days) and len(days) <= DAY_OPTIONS_MOST
    longest = written_record("on March " + ", ".join(map(str, range(1, 29))), {}, catalog)
    assert len(longest.days) <= DAY_OPTIONS_MOST and len(longest.questions["written_day"]["criteria"]) <= 255
    reading = reading_record(question, _stock_reading(question, catalog), catalog)
    fields = {"written_day": {**{days[f"2025-03-{day:02d}"]: p for day, p in ((2, 0.3), (5, 0.2), (9, 0.14), (11, 0.12), (16, 0.09), (20, 0.07), (23, 0.06))}, NONE: 0.001}, "date_relation": {"on": 0.95, NONE: 0.03}}
    read = composed_period_scores({}, replace(reading, days=record.days, year="2025"), fields)
    assert {name for name, score in read.items() if score > 0} == {f"period:2025-03-{day:02d}" for day in (2, 5, 9, 11, 16, 20, 23)}, read


def test_another_layouts_answer_names_the_kind_of_thing_asked_for() -> None:
    """"Which team has the best same-day solve rate?" was answered Vic, an agent, at very likely correct: the sheet laid out
    with a column for each agent read which of them is highest on the line of the rate (made-up support desk,
    2026-12-27). Where the sheet's own reading holds one column's values to be what is asked for, a layout's answer that
    names another column's is none, and the own one stands with its warning. Contrast: one that names a value of the
    column asked for, a heading no column holds, or a figure alone is weighed as any; and so is every one where the own
    reading holds no column to be asked for, or one of figures: whose they are stands beside them."""
    import engine.program.answer as path
    from engine.program.closed import column_asked
    from engine.program.language import Rank
    from engine.program.names import AVG, ENTITY_GROUP, HIGHEST
    catalog = _catalog()
    t, region, product, amount = catalog.tables[0].id, Col(catalog.tables[0].id, 0), Col(catalog.tables[0].id, 1), Col(catalog.tables[0].id, 2)
    ranked = Rank(ENTITY_GROUP, t, HIGHEST, (), amount, key=region, function=AVG)

    def given(kind, rows, words, mark, column=""):
        return path.Answer(kind=kind, program=ranked, rows=rows, read_as=words, mass=mark, uncertain=(), listed_read_as=(words,), listed_rows=(rows,), listed_answers=(answer_key(rows),),
                           probabilities={}, tokens=1, listed_programs=(ranked,), pick=0, mark=mark, column=column)

    def served(own, other):
        ways = {"": own, "by column": other}
        real, path._answered = path._answered, lambda question, prepared, tables, active_sheet=None, asked=None: ways[prepared.way]
        try:
            laid = path.Prepared(catalog, None, (), way="by column")
            return path.answer("which region is best", path.Prepared(catalog, None, (), arranged={laid.way: laid}), RequestTables(catalog)).read_as
        finally:
            path._answered = real

    own = given(WARNED, (("North", 60.0),), "as it lies", 0.4, column=region.name)
    assert served(own, given(ANSWERED, (("Pens", 200.0),), "by column", 0.99)) == "as it lies", "a product is no region"
    assert served(own, given(ANSWERED, (("Pens",), ("Ink",)), "by column", 0.99)) == "as it lies"
    for rows in ((("East", 240.5),), (("Highest amount", 240.5),), ((240.5,),), (("Pens", "East"),)):
        assert served(own, given(ANSWERED, rows, "by column", 0.99)) == "by column", rows
    assert served(replace(own, column=""), given(ANSWERED, (("Pens", 200.0),), "by column", 0.99)) == "by column"
    assert served(replace(own, column=amount.name), given(ANSWERED, (("Pens", 200.0),), "by column", 0.99)) == "by column", "amounts asked for, each with whose it is"
    # the column a reading holds to be what is asked for: the likeliest shown, held at one half or more
    _use_fake_reader()
    record = reading_record("which region is best", _stock_reading("which region is best", catalog), catalog)
    of = {name: option for option, name in record.options["shown"].items()}
    assert column_asked(record, {"shown": {of[f"shown:{region.name}"]: 0.8, of[f"shown:{product.name}"]: 0.1}}) == region.name
    assert column_asked(record, {"shown": {of[f"shown:{region.name}"]: 0.4, of[f"shown:{product.name}"]: 0.3}}) == "" == column_asked(record, {})


def test_the_loading_asks_what_a_column_of_numbers_with_a_mark_between_them_writes() -> None:
    """"How many plates does c have?" of "20,11" was 20.11 with no warning, and "Which rooms does Olga clean on Monday?" 101102
    (made-up sheets, 2026-12-28). The cells leave open whether they hold one number, several or one thing told by several, so
    the loading asks it of each such column once, with the headers beside it, and the compile holds the answer: the plates and
    rooms are counted and found one by one, in the sheet laid out by its items too, a match's sets stay the text they are, and
    a price list in euros and cents its numbers. Contrastive: a column whose numbers show themselves is not asked of ("12,500"),
    and an answer that says what the cells are read as already compiles nothing again."""
    from engine.program.closed import NUMBERS_OPTIONS, number_marks, number_records
    from engine.sheet.lists import DECIMALS, NUMBERS, ListForm
    rows = [["Cleaner", "Rooms", "Sets", "Price", "Visitors"], ["Olga", "12,14", "6,4", "24,90", "12,500"], ["Pete", "21,22,23", "7,5", "189,75", "9,800"], ["Rosa", "31", "6,2", "49,50", "101,000"], ["Sam", "32,33", "6,3", "31,40", "2,300"]]
    [(state, questions, keys)] = number_records(_catalog(rows))
    assert [state["columns"][key]["header"] for key in keys] == ["Rooms", "Sets", "Price"], state
    assert state["columns"]["c00"] == {"header": "Rooms", "other columns": ["Cleaner", "Sets", "Price", "Visitors"], "cells": ["21,22,23", "12,14", "32,33"]}, state
    assert set(questions["c00"]["criteria"]) == {"list", "one"} and set(questions["c01"]["criteria"]) == set(NUMBERS_OPTIONS) == set(questions["c02"]["criteria"]), "three numbers in a cell are no one number"
    assert "with a comma between them" in questions["c00"]["instructions"], questions["c00"]
    said = {"c00": {"list": 0.9, "one": 0.1}, "c01": {"one": 0.8, "list": 0.15, "number": 0.05}, "c02": {"number": 0.9, "list": 0.05, "one": 0.05}}
    told = number_marks(said, keys)
    assert ("Orders", 2, NUMBERS + ",") in told and ("Orders", 3, NUMBERS) in told and all(col != 4 or mark == NUMBERS + DECIMALS for _tab, col, mark in told), told
    assert number_marks({"c01": {"number": 0.9, "one": 0.1}}, keys) == [], "the sets are read as numbers already"
    assert number_marks({}, keys) == [] and number_records(_catalog([[row[0], row[4]] for row in rows])) == []

    def rule(name, question, state):
        if set(question["criteria"]) - set(NUMBERS_OPTIONS) or "columns" not in state or "other columns" not in state["columns"].get(name, {}):
            return {}
        return {{"Rooms": "list", "Sets": "one", "Price": "number"}[state["columns"][name]["header"]]: 0.97}
    _use_fake_reader()
    transport = FakeTransport(rule)
    prepared = _with_transport(transport, lambda: prepare(_workbook(rows)))
    table = prepared.catalog.tables[0]
    assert sum("other columns" in str(body) and "c02" in body["questions"] for body in transport.bodies) == 1, "one call for the three columns"
    assert table.list_columns == (1,) and table.list_forms[1] == ListForm(",", numbers=True) and list(table.items(1)) == [("12", "14"), ("21", "22", "23"), ("31",), ("32", "33")]
    assert table.texts[2] == ["6,4", "7,5", "6,2", "6,3"] and table.numbers[3] == [24.9, 189.75, 49.5, 31.4], (table.texts[2], table.numbers[3])
    by_item = prepared.arranged["by item"].catalog.tables[0]
    assert len(by_item.lines) == 8 and [texts for texts in by_item.texts if texts and "22" in texts] and [texts for texts in by_item.texts if texts and texts.count("6,4") == 2], by_item.texts


def test_the_mark_may_read_how_an_answer_stands_beside_the_other_lists() -> None:
    """A later list's answers were right 81 in 100 where the calls' probabilities marked them 87 in 100 (dev's 312,
    2026-12-28): the mark read each list's own calls and nothing of the lists beside it. Two facts say it (mark.LIST_FACTS):
    that the program is a later list's and none the stock list picked, and that another list's choice gives another answer.
    A formula that weighs them marks both answers of a disagreement lower, before the one served is chosen; one that does
    not marks as before. Contrastive: lists that pick one program stand beside each other with neither fact."""
    from unittest import mock

    from engine.program import mark
    from engine.program.mark import LIST_FACTS, MarkFormula
    above, both, own = "where Score is above 240", "where Age is above 60 and Score is above 240", "where Score is above the average of Score"
    facts = lambda said: {held.listing: tuple(held.choice.facts[name] for name in LIST_FACTS) for held in said.decided}     # noqa: E731
    apart, alike = _two_lists((above, 0.9), (both, 0.97)), _two_lists((above, 0.9), (above, 0.97))
    assert LIST_FACTS == ("later_list", "contested") and facts(apart) == {"stock": (0.0, 1.0), "late": (1.0, 1.0)} and facts(alike) == {"stock": (0.0, 0.0), "late": (0.0, 0.0)}, (facts(apart), facts(alike))
    third = _three_lists((above, 0.9), (above, 0.9), (own, 0.97))
    assert facts(third) == {"stock": (0.0, 1.0), "late": (0.0, 1.0), "kinds": (1.0, 1.0)}, facts(third)
    weighing = MarkFormula(tuple({"mass": 1.0, "later_list": -3.0, "contested": -0.5}.get(name, 0.0) for name in mark.FEATURES), 0.0, T_ERR, T_FLAG, T_SURE)
    with mock.patch.dict(globals(), {"_marks_on_mass": lambda: setattr(mark, "_FORMULA", weighing)}):
        weighed, same = _two_lists((above, 0.9), (both, 0.97)), _two_lists((above, 0.9), (above, 0.97))
    _marks_on_mass()
    assert apart.listing == "late" and weighed.listing == "stock" and weighed.rows != apart.rows, (apart.listing, weighed.listing)
    assert [one.choice.mark < other.choice.mark for one, other in zip(weighed.decided, apart.decided)] == [True, True]
    assert (same.mark, same.rows, same.kind) == (alike.mark, alike.rows, alike.kind)


def test_the_decisions_kept_are_the_sheets_own_whichever_layout_serves() -> None:
    """The mark's formula is fitted on the decisions an answer keeps (Answer.decided), and whether another layout of the
    sheet is read hangs on the marks it gives. With the served layout's decisions kept in the place of the sheet's own, a
    formula chose what it was fitted on: of "How many Washington counties had an estimated population of at least 500,000 in
    2026?" (fresh dev FD-0266) the sheet's own lists counted wrong and another layout right, and each of two fits undid the
    other (2026-12-28). Contrast: what is served is the other layout's as before, and a formula that holds the sheet's own
    answer decided serves that, both beside the same decisions."""
    from engine.program import mark
    _use_fake_reader()
    killed = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(KILLED, name="Killed")))
    reads = _counting_rule({"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count", "filter": "Rifles"}, _compared({"400": OVER}))

    def chooses(name, asked, state):
        if name != "reading":
            return reads(name, asked, state)
        years = _option(asked, "where Rifles is above 400")
        return {years: 0.9, NONE: 0.05} if years else {next(option for option in asked["criteria"] if option != NONE): 0.3, NONE: 0.6}

    def asked(prepared, flag):
        """The answer under a formula that holds an answer decided from ``flag`` up."""
        mark._FORMULA = mark.MarkFormula(tuple(1.0 if name == "mass" else 0.0 for name in mark.FEATURES), 0.0, 0.0, flag, 0.99)
        try:
            return _with_transport(FakeTransport(chooses), lambda: answer("in how many of the years did rifles kill more than 400 people", prepared, RequestTables(prepared.catalog)))
        finally:
            _marks_on_mass()
    kept = lambda said: [(held.listing, held.programs, held.choice.pick, held.choice.facts, held.differs, held.fresh, held.another) for held in said.decided]     # noqa: E731
    strict, loose, own = asked(killed, 0.7), asked(killed, 0.3), asked(_as_it_lies(killed), 0.7)
    assert "Killed by column" in strict.read_as and "Killed by column" not in loose.read_as and own.kind != ANSWERED, (strict.read_as, loose.read_as, own.kind)
    assert kept(strict) == kept(loose) == kept(own) and kept(own), (kept(strict), kept(own))
    assert strict.program not in own.listed_programs and strict.listed_programs[strict.pick] == strict.program, "what is shown of the answer is the layout's that serves"


TESTS = [
    test_a_kind_of_every_value_but_one_is_kept_by_the_one_it_leaves_out,
    test_a_figure_for_each_heading_is_of_its_lines_and_not_of_their_total,
    test_two_digits_with_letters_glued_on_are_ten_years_where_the_sheet_holds_such,
    test_a_figure_no_column_holds_is_worked_out_by_the_formula_the_calls_read,
    test_the_formulas_a_figure_can_be_are_written_over_the_columns_read,
    test_a_follow_up_call_left_unanswered_loses_no_answer,
    test_a_number_with_one_dot_is_asked_about,
    test_a_dotted_number_is_what_its_question_means_in_any_language, test_a_number_written_as_its_country_writes_it_bounds_its_column,
    test_a_figure_asked_of_the_top_group_stands_first_in_its_answer,
    test_figures_of_two_units_are_held_against_each_other_in_full_and_never_as_written,
    test_what_a_title_or_a_note_says_is_an_answer, test_what_one_row_or_column_a_note_is_said_of_is_an_answer, test_only_a_list_that_holds_a_note_is_told_that_a_reading_may_be_one, test_of_more_notes_than_the_call_offers_those_of_the_questions_words_are_kept, test_an_answer_of_a_note_is_not_weighed_by_what_the_holding_call_was_not_shown, test_a_kinds_answer_is_weighed_against_the_choice_that_decided, test_the_columns_that_hold_one_sort_of_thing_are_asked_of_at_the_loading, test_what_says_there_is_none_in_a_laid_out_column_says_so_of_its_cells, test_a_question_about_headings_is_asked_of_the_sheet_laid_out_by_its_cells, test_what_a_question_denies_of_the_cells_is_absent_from_all_of_them,
    test_the_absence_call_reads_the_table_the_things_have_no_line_in, test_an_absence_that_finds_nobody_says_so,
    test_the_amount_call_reads_what_a_line_comes_to, test_a_column_and_the_copies_of_it_a_key_puts_on_other_tables_are_read_alike, test_a_gap_reads_one_column_less_the_other_before_how_far_apart_they_are, test_the_names_call_reads_whose_name_a_column_holds, test_a_stamps_time_is_shown_where_a_listed_reading_reads_it,
    test_a_reading_that_leaves_out_stated_summaries_carries_the_group_questions_probability,
    test_a_questions_texts_never_wait_behind_a_background_encoding_on_the_endpoint,
    test_every_embedding_call_sees_the_requests_deadline, test_every_embedding_call_waits_for_its_lanes_bound,
    test_a_questions_texts_go_to_the_endpoint_as_small_calls_at_once,
    test_the_model_worker_runs_on_the_threads_its_process_set,
    test_the_reading_and_the_choice_read_a_small_workbook_whole,
    test_a_sheet_only_its_cells_parts_take_past_the_limit_is_held_whole, test_a_workbook_too_large_to_show_whole_is_shown_in_the_columns_its_readings_read,
    test_a_sources_similarity_is_read_on_bge_m3s_scale,
    test_a_warmed_reader_owns_its_weights_and_reads_the_same,
    test_a_candidates_probability_is_summed_over_the_same_answer, test_the_answer_is_served_by_the_reading_the_choice_preferred, test_an_answer_worded_like_another_is_warned_never_asked_back, test_ties_go_to_the_earlier_listing, test_the_marks_cuts_err_warn_and_answer,
    test_the_mark_not_the_choices_none_decides_an_answer_is_very_likely_wrong, test_nothing_listed_errs, test_the_top_group_and_its_figure_are_two_answers, test_answer_key_tells_rows_apart, test_the_hitab_grader_reads_the_gold_list_at_its_decimals, test_every_fresh_set_is_read_as_a_client_sends_its_workbooks,
    test_sheet_state_describes_every_column_with_three_examples, test_sheet_state_names_a_family_table_by_all_its_tabs, test_a_workbook_of_several_tabs_names_the_tab_in_view,
    test_reading_record_offers_each_slot_its_coordinates, test_a_value_the_question_names_is_offered_past_the_options, test_written_day_questions_need_a_year_and_a_day_number, test_a_year_written_with_letters_offers_the_ten_or_hundred_years_it_begins, test_a_sheet_without_days_or_years_asks_no_period, test_a_list_of_numbers_is_read_from_each_rows_figure, test_a_label_holding_a_digit_is_no_number, test_the_fresh_grader_takes_a_right_answer_in_the_sheets_own_form, test_the_fresh_grader_reads_a_month_alone_in_the_year_the_question_fixes, test_the_fresh_grader_names_months_in_english_wherever_it_runs, test_the_stated_number_question_offers_the_fractions_a_share_is_compared_with, test_a_number_under_a_magnitude_is_read_at_its_size, test_a_stated_magnitude_is_read_in_the_unit_a_table_writes_its_figures_in, test_a_columns_value_that_stands_for_its_others_is_read_once_at_the_workbooks_loading, test_a_line_of_rates_headed_by_its_own_column_is_asked_and_set_apart, test_a_line_naming_several_things_is_one_of_the_tables_own, test_every_column_is_asked_its_groups_and_one_request_once, test_a_stated_summary_leaves_the_reading_request_of_a_question_naming_another_value_as_it_was, test_a_figure_asked_by_its_sign_compares_with_zero, test_a_fall_asked_by_its_size_and_a_figure_asked_as_times_another, test_the_order_call_reads_an_order_stated_for_ties, test_a_figure_asked_rounded_or_in_a_unit_is_stated_so, test_the_count_question_says_when_three_or_more_values_are_named, test_the_second_of_a_ranking_is_one_line_or_group, test_the_year_question_asks_for_a_comparison_not_the_year_of_the_rows, test_an_option_names_its_column_past_the_columns_state_lists, test_a_family_and_the_tabs_it_merges_hold_one_column, test_a_tables_section_is_offered_as_a_column_the_answer_may_show, test_a_measure_answer_names_the_peer_sets_behind_its_columns, test_two_years_a_measure_answer_reads_name_the_run_between_them, test_the_run_between_two_ends_the_question_states, test_fused_reading_reads_the_api_against_the_uniform_share_and_values_against_none, test_value_sets_ask_about_the_likeliest_values, test_a_value_on_tables_of_one_column_name_is_one_value, test_a_question_naming_five_values_reads_them_as_one_set, test_choice_record_lists_each_candidate_with_its_answer_and_none, test_three_columns_a_question_adds_are_named_though_none_of_them_is_its_answer, test_a_column_written_in_parts_is_asked_of_at_the_loading, test_the_texts_that_say_a_line_has_none_are_asked_of_once_at_the_loading, test_a_line_for_what_is_left_over_is_found_at_the_loading_and_asked_of_with_the_question, test_a_question_about_the_items_of_a_cell_is_asked_of_the_sheet_laid_out_by_them, test_which_lines_a_mark_sets_apart_is_asked_of_the_question, test_the_letters_after_a_columns_numbers_are_asked_of_at_the_loading, test_the_letters_before_a_columns_numbers_are_asked_of_once_in_words_of_their_own, test_what_the_figures_of_a_cell_say_together_is_asked_of_the_question, test_what_the_figures_call_reads_joins_the_kinds_lists_reading, test_lines_kept_by_a_figure_of_two_columns_are_told_from_the_figure_asked,
    test_the_request_body_is_sorted_and_hashable, test_one_comparison_word_reads_two_numbers_as_two_bounds,
    test_a_number_of_things_or_of_a_date_bounds_no_column, test_three_or_more_numbers_that_name_cells_are_named_together,
    test_a_number_is_held_against_a_column_as_the_question_says_it_there, test_a_number_of_things_each_has_is_exactly_that_many,
    test_a_week_an_hour_or_a_day_bounds_the_column_that_numbers_them, test_two_ranges_and_two_stretches_of_time_are_read_under_one_comparison, test_a_count_beside_a_bound_is_that_many, test_a_number_in_words_beside_a_bound_keeps_its_own_comparison, test_a_share_in_words_is_not_how_many_things_there_are,
    test_half_the_people_is_fifty_in_a_column_of_percents,
    test_a_number_the_question_states_twice_is_read_twice, test_the_numbers_of_three_ranges_are_spent_on_them,
    test_the_groups_a_question_tells_apart_by_a_number_are_a_figure_each, test_a_range_open_the_other_way_is_no_group, test_a_range_stands_beside_the_other_numbers_of_its_question,
    test_a_cell_that_ends_a_range_says_nothing_against_the_range,
    test_a_range_with_a_plain_hyphen_keeps_the_lines_between_its_ends,
    test_a_decided_stock_answer_is_unmoved_by_late_evidence,
    test_a_late_answer_is_taken_only_after_an_undecided_stock_choice, test_where_no_list_decides_a_likelier_later_answer_is_served, test_the_likelier_of_two_decided_answers_is_served,
    test_a_kinds_answer_is_taken_where_neither_earlier_choice_decided, test_the_likeliest_of_three_decided_answers_is_served, test_two_lists_that_choose_two_answers_stand_against_each_other,
    test_a_number_that_looks_like_a_year_is_an_amount_where_the_question_compares_with_it,
    test_a_number_with_an_s_glued_on_is_the_ten_numbers_it_begins, test_a_number_with_a_minus_sign_is_read_below_zero,
    test_a_question_writes_its_numbers_as_its_sheet_does,
         test_a_time_by_the_twelve_hour_clock_is_the_time_a_cell_writes, test_days_of_the_week_are_a_period_of_any_week,
         test_a_part_of_a_text_is_a_condition_the_question_states, test_an_item_a_question_names_is_an_option_by_its_own_name, test_a_part_named_by_a_word_for_a_sign_or_written_in_a_numbers_digits_is_a_condition, test_the_formula_answer_reads_the_four_row_operators, test_the_kinds_call_reads_the_kinds_of_question_the_language_had_no_form_for,
         test_the_kinds_call_reads_the_time_of_day,
         test_the_kinds_call_reads_a_bound_that_is_a_multiple_or_standard_deviations_of_a_figure,
         test_answer_reads_decodes_and_chooses_through_its_calls, test_said_spans_are_the_questions_own_words,
    test_said_words_join_the_reading_only_above_none, test_a_contained_word_reads_the_apis_term_for_it, test_an_either_or_is_answered_in_the_questions_words, test_an_answer_carries_one_of_four_marks_from_the_engine_alone,
    test_a_yes_two_layouts_agree_on_is_served_in_the_decided_ones_words,
    test_a_failed_call_reaches_the_caller, test_a_finished_answer_outlives_a_failed_later_call,
    test_days_whose_table_shows_no_order_take_the_workbooks_or_the_one_the_api_is_sure_of, test_a_long_column_of_days_in_digits_is_read_by_rule,
    test_a_batch_another_run_is_writing_is_read_to_its_last_whole_line, test_packing_a_batch_again_keeps_what_was_packed, test_text_dates_are_typed_when_the_workbook_loads, test_a_stretch_of_days_is_the_day_it_begins_and_two_short_figures_a_day_and_its_year, test_dates_typed_on_one_tab_compile_that_tab_alone_again, test_digit_dates_ask_the_order_only_when_the_column_never_shows_it,
    test_months_under_a_years_heading_are_read_and_are_no_values, test_a_run_of_months_is_the_range_between_its_ends, test_two_years_under_between_are_one_range,
    test_the_dev_replay_runs_from_a_clean_clone,
    test_a_questions_encoding_runs_before_a_background_encoding, test_a_question_waiting_on_texts_in_flight_raises_their_job,
    test_a_texts_vector_is_computed_at_one_shape_whatever_is_read_beside_it,
    test_the_kinds_call_reads_a_figure_of_the_few_highest_or_lowest_numbers,
    test_the_kinds_call_reads_two_parts_of_one_column_and_a_lists_number_of_items,
    test_the_kinds_call_reads_the_highest_groups_figure_against_the_lowests,
    test_the_kinds_call_reads_a_figure_of_the_few_rows_another_column_picks,
    test_the_kinds_call_reads_a_question_of_the_sheet_itself,
    test_a_month_written_without_its_year_is_read_beside_the_reading_call, test_a_day_written_without_its_year_is_a_day_of_the_sheets_year,
    test_an_amount_is_read_at_the_magnitude_the_question_writes_it_in,
    test_each_end_of_a_range_is_at_the_size_it_is_written_in,
    test_a_loss_told_by_its_size_is_read_beside_the_reading_call, test_three_periods_named_in_a_row_are_one_stretch, test_the_number_a_rate_is_per_is_read_beside_the_reading_call, test_a_bound_beside_the_number_a_rate_is_per_is_kept, test_an_amount_of_zero_is_read_beside_a_blank,
    test_the_division_asked_for_is_the_one_the_question_words,
    test_a_stretch_of_time_is_said_of_one_date_or_of_both,
    test_the_table_whose_lines_the_question_asks_about_is_asked_where_two_hold_its_figure,
    test_a_question_for_all_of_them_in_order_is_read_beside_the_kinds_call, test_the_sorted_call_reads_the_weeks_quarters_and_decades_a_question_groups_by, test_ten_years_with_no_century_are_the_latest_the_sheet_holds, test_a_list_wanted_in_order_is_served_in_that_order_though_an_earlier_list_holds_its_names,
    test_several_figures_of_a_line_are_held_to_one_limit,
    test_figures_asked_for_side_by_side_are_one_answer, test_a_figure_of_each_of_several_columns_is_one_row_a_column, test_which_figures_are_asked_side_by_side_is_read_a_column_at_a_time,
    test_the_columns_a_question_reads_together_are_asked_one_by_one, test_the_values_a_question_keeps_by_what_they_are_are_one_condition, test_the_values_asked_one_by_one_are_those_of_a_text_column_no_value_of_which_is_named, test_what_the_meant_call_says_of_each_value_is_one_term_on_the_values_kept,
    test_a_yes_or_a_no_answers_the_question_as_it_is_put,
    test_a_settled_answer_is_not_replaced_by_the_sheet_of_its_items,
    test_nobody_and_a_blank_cell_are_answers_a_question_can_have, test_a_list_says_three_times_that_nothing_is_so_and_never_of_a_run_that_failed, test_nobody_is_weighed_among_the_answers_of_a_sheets_layouts,
    test_a_number_the_question_writes_twice_is_asked_how_it_bounds,
    test_the_days_a_column_of_plain_years_writes_are_read,
    test_readings_that_begin_alike_are_shown_whole,
    test_what_the_times_of_a_column_say_is_asked_of_at_the_loading, test_a_stated_number_is_the_time_the_question_says, test_a_length_of_time_stated_in_two_parts_is_one_number, test_a_time_whose_number_is_written_as_a_word_is_read_with_its_unit,
    test_a_figure_is_served_in_the_unit_asked_though_the_stock_list_holds_it_in_none,
    test_a_part_of_the_day_and_the_unit_an_answer_is_asked_in, test_the_clock_call_asks_of_a_days_time_only_where_a_sheet_writes_one, test_when_is_answered_with_its_time_and_on_which_days_with_the_days, test_which_moment_began_what_another_ends_is_asked_at_the_loading, test_a_stretch_of_a_year_is_read_by_its_halves_and_its_months, test_a_half_or_a_quarter_is_one_of_the_year_the_sheet_keeps, test_a_stretch_of_a_sheets_columns_is_taken_together,
    test_how_long_lies_between_two_dates_is_asked_of_the_question, test_a_date_written_without_a_year_is_read_at_the_loading,
         test_a_table_whose_columns_differ_says_each_columns_unit,
    test_a_line_that_adds_up_others_is_asked_by_its_name_at_the_loading, test_a_line_kept_in_its_list_leaves_others_to_be_asked_of, test_a_total_of_two_lines_is_asked_of_by_its_name_and_set_apart, test_totals_that_make_up_the_whole_list_between_them_are_asked_of_by_no_call, test_a_line_the_sheet_holds_a_record_is_one_where_the_loading_lays_it_out_anew, test_a_label_alone_on_its_line_is_asked_at_the_loading_whether_it_heads_the_lines_under_it, test_a_name_alone_under_a_list_is_asked_of_and_every_label_once_the_lists_totals_are_known,
    test_one_rule_says_which_tab_a_question_asks_about,
    test_a_column_only_another_tab_has_is_asked_of_that_tab,
    test_a_period_counted_from_the_day_a_question_is_asked_on_is_its_range_of_dates,
    test_a_line_the_question_does_not_ask_for_is_left_out_of_the_answer_served,
    test_a_line_the_question_does_not_ask_for_is_left_out_of_a_later_list_that_serves,
    test_a_date_without_a_year_is_one_near_the_day_the_question_is_asked_on,
    test_a_day_without_a_year_is_no_cell_of_another_year,
    test_a_question_that_writes_no_day_is_asked_as_before, test_the_day_a_question_is_asked_on_is_asked_once_for_every_layout,
    test_a_day_held_both_kept_and_left_out_is_asked_about,
    test_the_side_calls_answer_shares_out_what_the_two_options_held,
    test_a_period_counted_from_a_day_is_the_calendars,
    test_a_question_that_says_its_day_is_answered_from_the_dates_it_counts_from_it,
    test_the_dated_set_holds_an_answer_to_the_period_asked,
    test_a_table_is_laid_out_anew_only_for_a_question_that_reads_it, test_a_second_table_read_in_one_laid_out_sheet_has_a_number_of_its_own, test_the_times_call_reads_which_lines_are_data_once,
    test_a_sheet_laid_out_anew_is_read_again_only_where_its_groups_say_something,
    test_a_long_columns_names_written_many_ways_ask_a_few_questions,
    test_a_price_lists_line_is_kept_in_its_list_by_the_loading,
    test_what_several_columns_of_a_line_come_to_is_read_by_a_call_of_its_own,
    test_a_figure_is_worked_out_from_more_columns_than_a_formula_names,
    test_a_list_of_more_than_six_named_values_is_kept_whole,
    test_a_list_a_question_writes_out_is_offered_beside_another_condition,
    test_every_number_and_day_of_a_list_is_asked_about,
    test_another_layouts_answer_names_the_kind_of_thing_asked_for,
    test_the_loading_asks_what_a_column_of_numbers_with_a_mark_between_them_writes,
    test_the_mark_may_read_how_an_answer_stands_beside_the_other_lists,
    test_the_decisions_kept_are_the_sheets_own_whichever_layout_serves,
]

if __name__ == "__main__":
    print("=== the program path with the Decisions API: records, fusion, the per-answer decision, date typing ===")
    failed = skipped = 0
    for t in TESTS:
        try:
            t()
        except Skipped as why:
            skipped += 1
            print(f"  SKIP  {t.__name__}: {why}")
        except Exception as exc:                                     # noqa: BLE001
            failed += 1
            print(f"  FAIL  {t.__name__}: {type(exc).__name__}: {str(exc)[:600]}")
    print(f"test_answer: {len(TESTS) - failed - skipped} passed, {skipped} skipped, {failed} failed")
    sys.exit(1 if failed else 0)
