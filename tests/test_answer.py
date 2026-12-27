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
from engine.program.names import PERCENT_OP, SAID_ABOVE, SLOT_CONTAINS, SLOT_NUMBER, SLOT_PERIOD, SLOT_ROW_OP, SLOT_SAID, SLOT_VALUE, STARTS, coordinate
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
    state) -> {option: weight} for the options it favours; the rest share what is left."""

    def __init__(self, rule):
        self.rule, self.bodies = rule, []

    def __call__(self, payload: bytes) -> dict:
        body = json.loads(payload.decode("utf-8"))
        self.bodies.append(body)
        state = json.loads(body["input"][len("STATE:\n"):])
        answers = {}
        for name, question in body["questions"].items():
            favoured = self.rule(name, question, state) or {}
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
        assert f"Submitted falls in {read}" in said.read_as, (named, said.read_as)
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
        return {span for line in said.listed_read_as for span in re.findall(r"Submitted falls in (\S+)", line)}, asked, reading_calls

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
    workbook that holds days or years; every other question's calls are what they were."""
    from engine.program.closed import asked_on_record
    for question in ("How many orders came in last month?", "total amount for East in 2024", "orders before March 10, 2024", "orders in 2024-03"):
        assert asked_on_record(question, _catalog(DATED)) == ({}, {}, {}), question
        assert not any("asked_on" in body["questions"] for body in _dated(question)[1]), question
    dated = "How many orders came in last month? Today is Tuesday, 2024-03-19."
    assert asked_on_record(dated, _catalog([[row[0], row[2]] for row in DATED])) == ({}, {}, {}), "no column of days to count"
    state, questions, mapping = asked_on_record(dated, _catalog(DATED))
    assert state == {"question": dated} and set(questions) == {"asked_on", "counted_days", "counted_many", "counted_side", "counted_weekday"} and mapping == {"d00": "2024-03-19"}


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
    held = {number("1"): 4.0, number("2024"): 8.0, number("40"): 0.3, number("7"): -1.0}
    assert magnitude_scores(held, {"g06": 0.9, NONE: 0.05}, {3, 6}) == {**held, number("1000"): 4.0, number("1"): 4.0, number("40000"): 0.3, number("40"): 0.3}, "the numbers it holds above zero, under a thousand, in each table's unit"
    # no table states a unit: the number at its full size and at each smaller unit of magnitude too (2026-12-22: "worth
    # more than 50 billion dollars" on net worths written in millions under the header "finalWorth" kept no line)
    assert magnitude_scores(held, {"g06": 0.9, NONE: 0.05}, late=True) == {**held, number("1000000"): 4.0, number("1000"): 4.0, number("40000000"): 0.3, number("40000"): 0.3}
    assert magnitude_scores(held, {"g06": 0.9, NONE: 0.05}) == {**held, number("1000000"): 4.0, number("40000000"): 0.3}, "the stock reading: full size alone"
    assert magnitude_scores(held, {"g06": 0.2, NONE: 0.7}) == held and magnitude_scores(held, None) == held, "no magnitude likelier than none"
    assert magnitude_scores({number("3.5"): 2.0}, {"g09": 0.8, NONE: 0.1}, late=True) == {number("3.5"): 2.0, number("3500000000"): 2.0, number("3500000"): 2.0, number("3500"): 2.0}
    assert magnitude_scores({number("50"): 2.0}, {"g09": 0.8, NONE: 0.1}, {0}, late=True) == {number("50"): 2.0, number("50000000000"): 2.0, number("50000000"): 2.0, number("50000"): 2.0}, "asked, and no table states one"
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
    assert set(magnitude_scores({number("100"): 1.0}, millions, late=True)) == {number("100"), number("100000000"), number("100000")}, "no unit asked: full size, and each smaller unit"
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
        ("Orders", 2, ["Albany", "Bronx", "Erie", "Kings"]), ("Orders", 4, ["15-19", "20-29", "30-39", "40+", "Total"])]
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
    assert set(asked["answer_places"]["criteria"]) == {"p00", "p01", "p02", "p03", "p04", NONE} and set(asked["answer_unit"]["criteria"]) == {"u09", "u12", NONE}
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
    from engine.program.closed import value_set_scores
    head = ["County", "Patients", "Spending"]
    more = ({"name": "AK", "rows": [head, ["BETHEL", 12, 3], ["NOME", 30, 4], ["SITKA", 50, 6]]}, {"name": "AZ", "rows": [head, ["GILA", 70, 8], ["PIMA", 90, 9], ["YUMA", 40, 2]]})
    catalog = _catalog([head, ["HAWAII", 4848, 10], ["MAUI", 2444, 20], ["KAUAI", 900, 5]], name="HI", more=more)
    family = next(table for table in catalog.tables if table.kind == "family")
    pairs = family_columns(catalog)
    assert (f"{family.id}.1", "t0.0") in pairs and ("t0.0", f"{family.id}.1") in pairs and (f"{family.id}.2", "t2.1") in pairs
    assert not [pair for pair in pairs if f"{family.id}.0" in pair], "the column naming each line's tab is the family's own"
    assert pairs <= prepare_catalog(catalog).linked and not family_columns(_catalog())
    names = [f"value:{family.id}.1=maui", f"value:{family.id}.1=hawaii", "value:t0.0=maui", "value:t0.0=hawaii"]
    both = {"sae": 0.9, NONE: 0.05}     # the set of the first two values: both counties, on the family
    apart = value_set_scores({}, names, both)
    as_one = value_set_scores({}, names, both, pairs)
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
    set_question, names = value_set_question(record, fields)
    assert names == [record.options["value"][east], record.options["value"][west]]
    assert list(set_question["criteria"]) == ["saa", "sab", "sac", NONE] and set_question["criteria"]["sac"] == "Region = 'East' and Region = 'West'"
    fused = fused_reading(named, record, fields, names, {"saa": 0.05, "sab": 0.05, "sac": 0.85, NONE: 0.05})
    assert fused.reading.scores[names[0]] > 0 and fused.reading.scores[names[1]] > 0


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
    set_question, names = value_set_question(record, fields)
    assert len(names) == 5 and len(set_question["criteria"]) == 2 ** 5, (len(names), len(set_question["criteria"]))
    every = next(option for option, text in set_question["criteria"].items() if all(f"'{fuel}'" in text for fuel in fuels))
    fused = fused_reading(named, record, fields, names, {**{option: 0.0 for option in set_question["criteria"]}, every: 0.95, NONE: 0.05})
    assert all(fused.reading.scores[name] > 0 for name in names)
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
    prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(rows, name=name)))
    said = _with_transport(FakeTransport(rule), lambda: answer(question, prepared, RequestTables(prepared.catalog)))
    # the late list where the choice was asked on it: a late form stands in it alone
    lines, held = (said.late_read_as, said.late_rows) if said.late_asked else (said.listed_read_as, said.listed_rows)
    return said, {line: rows[0][0] for line, rows in zip(lines, held) if len(rows) == 1 and len(rows[0]) == 1 and line.startswith("the number of lines on")}


PEOPLE = [["Name", "Age", "Score", "Joined", "Seen"],
          ["Ann Lee", 65.0, 250.0, "2024-01-05", "09:15"], ["Bo Ray", 61.0, 200.0, "2024-01-06", "18:00"], ["Cy Abbot", 52.0, 300.0, "2024-01-07", "18:30"],
          ["Di Moss", 59.0, 260.0, "2024-01-08", "21:05"], ["Ed Lane", 50.0, 100.0, "2024-02-10", "06:10"], ["Fay Abel", 70.0, 241.0, "2024-02-12", "17:59"],
          ["Gus Low", 49.0, 500.0, "2024-03-02", "12:00"], ["Al Hart", 60.0, 240.0, "2024-03-03", "00:06"]]


def _compared(way, asked=None):
    """The compared call's answers: each stated number under the option ``way`` names for it by a word, else none."""
    def answer(question):
        number = question["instructions"].split("the number ", 1)[1].split(".", 1)[0]
        if asked is not None:
            asked.append(number)
        needle = way.get(number)
        return {_option(question, needle): 0.9, NONE: 0.1} if needle else {NONE: 0.9}
    return {f"compared_{at}": answer for at in range(4)}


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
    said, listed = _count_listed("how many items cost more than 2000", PRICED, _counting_rule(reads, _compared({"2000": "above it"}, asked)), name="Items")
    assert asked == ["2000"], asked
    assert listed.get('the number of lines on "Items" where Price is above 2000') == 3, listed     # Desk, Sofa, Bed
    from engine.program.closed import COMPARED, compared_record, compared_scores
    year = {"period:2000": 0.9}
    state, questions, numbers = compared_record("how many items were listed in 2000", year)
    assert list(numbers.values()) == ["2000"] and len(questions) == 1, (questions, numbers)
    assert compared_scores(year, {COMPARED + "2000": {NONE: 0.9, "c00": 0.05}}) == year, "a year the call holds no bound adds nothing"
    said = {COMPARED + "2000": {NONE: 0.01, "c00": 0.9}}
    bound = compared_scores({**year, "comparison:>": 1.0, "value:t0.1=2000": 3.0}, said)
    # only where the reading itself reads a comparison: the call sees the question alone, and "aged 70 and older" over
    # columns of age groups compares no cell (fresh dev FD-0536, 2026-12-23)
    assert compared_scores({**year, "value:t0.1=2000": 3.0}, said) == {**year, "value:t0.1=2000": 3.0}
    assert bound["number:2000"] > 0 and bound["bounds:2000=>"] > 0 and bound["comparison:>"] > 0 and bound["value:t0.1=2000"] < 0, bound
    assert compared_record("how many items are there", {"number:5": 0.3}) == ({}, {}, {}), "one plain number is not asked"
    # a number the call holds to bound no figure ("the three largest ... in 2023") keeps the conditions the reading
    # builds for it: the call adds nothing
    counted = {"number:3": 0.3, "period:2023": 0.9, "comparison:>": 1.0}
    assert compared_scores(counted, {COMPARED + "3": {NONE: 0.9, "c00": 0.05}, COMPARED + "2023": {NONE: 0.9}}) == counted
    # a number's own comparison is its comparison at each size the magnitude call restates it in ("over 100 million")
    from engine.program.closed import magnitude_scores, MAGNITUDES
    million = next(option for option, power in MAGNITUDES.items() if power == 6)
    sized = magnitude_scores({"number:100": 0.3, "bounds:100=>": 2.0}, {million: 0.9, NONE: 0.05})
    assert sized.get("number:100000000") == 0.3 and sized.get("bounds:100000000=>") == 2.0, sized
    # a range's end joins as a stated number and no bound: the range question and decoder.range_ends build the range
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
    said, listed = _count_listed("how many people over 60 have a score above 240", PEOPLE, _counting_rule(reads, _compared({"60": "above it", "240": "above it"}, asked)))
    assert sorted(asked) == ["240", "60"], asked
    # Ann Lee (65, 250) and Fay Abel (70, 241); Bo Ray's score and Al Hart's age and score are no higher
    assert ends(listed, "where Age is above 60 and Score is above 240", "where Score is above 240 and Age is above 60") == [2], listed
    # each number under its own comparison: "over 60 with a score below 240" (the reading's one comparison says above)
    said, listed = _count_listed("how many people over 60 have a score below 240", PEOPLE, _counting_rule(reads, _compared({"60": "above it", "240": "below it"})))
    assert ends(listed, "where Age is above 60 and Score is below 240", "where Score is below 240 and Age is above 60") == [1], listed     # Bo Ray
    assert not ends(listed, "where Age is below 60 and Score is above 240", "where Score is above 240 and Age is below 60"), "a number is built under its own comparison alone"
    # the call says neither number is a bound: the word is one condition's, as before
    said, listed = _count_listed("how many people over 60 have a score above 240", PEOPLE, _counting_rule(reads, _compared({})))
    assert ends(listed, "where Age is above 60 and Score is above 240", "where Score is above 240 and Age is above 60") == [], listed


def _two_lists(stock, late, bodies=None, evidence=True, rows=None):
    """The answer to a question of two bounds over PEOPLE (or ``rows``) with the choice answered per list: ``stock``
    and ``late`` each (a word of the option to pick or None for none, its probability). The late list is the one that
    holds the two bounds as two conditions; ``evidence``: whether the compared call reads the bounds at all. bodies:
    each choice call's state and question, as sent."""
    import json
    late_line = "where Age is above 60 and Score is above 240"
    reads = {"form": "agg", "aggregate": "count", "comparison": ">", "answer_type": "count", "filter": [("Age", 0.5), ("Score", 0.45)]}
    inner = _counting_rule(reads, _compared({"60": "above it", "240": "above it"} if evidence else {}))

    def rule(name, question, state):
        if name != "reading":
            return inner(name, question, state)
        if bodies is not None:
            bodies.append(json.dumps([state, question], sort_keys=True))
        needle, p = late if _option(question, late_line) is not None else stock
        if needle is None:
            return {NONE: p}
        return {_option(question, needle): p, NONE: round(1.0 - p, 6)}
    return _count_listed("how many people over 60 have a score above 240", PEOPLE if rows is None else rows, rule)[0]


def test_a_decided_stock_answer_is_unmoved_by_late_evidence() -> None:
    """Two lists, stock first (owner, 2026-12-23). Until then every form's candidates entered the one list the choice
    was asked about, and the mark was fitted on the lists before them: on the keep gate of the forms a table's own
    columns invite, 7 of 10 harmful events were another candidate picked on a changed list (four of them in place of
    a right answer already shown as correct) and 2 a mark moved on a program the forms did not change (beat-frontier
    REVIEW2). The stock list is asked first and a decided answer stands: the same answer, reading, mark, kind, list
    and probabilities as with no late evidence, and the stock choice's body holds no late candidate, wherever the
    late choice does not mark another answer of its own the likelier (test_the_likelier_of_two_decided_answers_is_served).
    Negative: an undecided stock answer is where the late list is read (the next test)."""
    above = "where Score is above Age"
    with_bodies, without_bodies = [], []
    plain = _two_lists((above, 0.95), (None, 0.9), without_bodies, evidence=False)
    assert plain.kind == ANSWERED and not plain.late, (plain.kind, plain.mark)
    moved = _two_lists((above, 0.95), ("where Age is above 60 and Score is above 240", 0.9), with_bodies)
    assert moved.late_asked and not moved.late, "the choice was asked on the late list and decided there at a lower mark: the stock answer stands"
    stock_body = [body for body in with_bodies if "where Age is above 60 and Score is above 240" not in body]
    assert len(with_bodies) == 2 and len(stock_body) == 1 and stock_body[0] in without_bodies, "the stock choice's body is the one sent with no late evidence"
    for field in ("kind", "program", "rows", "read_as", "mass", "mark", "sure", "pick", "runner_up", "listed_read_as", "listed_rows", "listed_answers", "probabilities"):
        assert getattr(moved, field) == getattr(plain, field), field
    assert "where Age is above 60 and Score is above 240" not in " ".join(moved.listed_read_as), "no late candidate in the stock list"


def test_a_late_answer_is_taken_only_after_an_undecided_stock_choice() -> None:
    """The late answer is served, with its own mark, only where the stock choice did not decide and the late choice
    decides on another program. Each other case keeps the stock answer, its mark and the retry it owes: a late choice
    that decides nothing (its pick under none: the keep gate lost a right answer to the largest of tiny probabilities,
    and a very likely wrong answer its retry to a late mark that only rose to likely wrong), and a late choice that
    decides on the stock answer's own program, where the stock mark stands (a mark crossed a cut on an unchanged
    program ten times on the gate's public sets)."""
    both = "where Age is above 60 and Score is above 240"
    above = "where Score is above Age"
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


# PEOPLE with the scores of all but two lines under their ages: the two lines over 60 with a score above 240 are the
# two whose score is above their age, so the late list's form and the stock list's return one answer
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
    both, above = "where Age is above 60 and Score is above 240", "where Score is above Age"
    bodies, plain_bodies = [], []
    plain = _two_lists((above, 0.95), (None, 0.9), plain_bodies, evidence=False)
    taken = _two_lists((above, 0.95), (both, 0.99), bodies)
    assert plain.kind == ANSWERED and plain.rows == ((8,),) and not plain.late
    assert taken.late and taken.kind == ANSWERED and taken.rows == ((2,),) and taken.read_as.endswith(both) and taken.mark > plain.mark, (taken.kind, taken.read_as, taken.mark)
    assert both in " ".join(taken.listed_read_as), "the served list is the late one"
    stock_body = [body for body in bodies if both not in body]
    assert len(bodies) == 2 and len(stock_body) == 1 and stock_body[0] in plain_bodies, "the stock choice's body is as before, and no choice is added"
    # contrast: the late choice decides on its own form at no higher a mark
    for late in ((both, 0.95), (both, 0.9)):
        kept = _two_lists((above, 0.95), late)
        assert kept.late_asked and not kept.late and (kept.kind, kept.rows, kept.mark, kept.read_as) == (plain.kind, plain.rows, plain.mark, plain.read_as), late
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
    inner = _counting_rule(reads, _compared({"60": "above it", "240": "above it"}))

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


def test_a_kinds_answer_is_taken_only_where_neither_earlier_choice_decided() -> None:
    """Three lists, each asked in order: the kinds list holds the forms the kinds call reads among the late list's
    programs, and its answer is served only where neither the stock choice nor the late one decided and its own choice
    decides on a form of its own. Entered on the late list, a kind's forms took every place of it: "which three states
    each had more than one million enrollees" lost the answer the late list had decided, to fifty kept-groups forms
    with no plain filter among them (fresh dev, 2026-12-23). A decided stock answer and a decided late answer stand,
    each field and each choice body the same as with no kind read; a kinds choice that decides nothing, or decides on
    a program an earlier list held, leaves the stock answer, its mark and the retry it owes."""
    both, above, own = "where Age is above 60 and Score is above 240", "where Score is above Age", "where Score is above the average of Score"
    taken = _three_lists((None, 0.9), (None, 0.9), (own, 0.99))
    assert taken.kinds and not taken.late and taken.kind == ANSWERED and taken.rows == ((2,),) and taken.read_as.endswith(own), (taken.kind, taken.read_as)
    assert own in " ".join(taken.listed_read_as) and both in " ".join(taken.listed_read_as), "the served list is the kinds one: its own forms among the late list's"
    assert own not in " ".join(taken.late_read_as), "no form of the kinds list on the late list"
    # a decided stock answer stands, the same in every field as with no kind read, and so do both earlier bodies
    with_bodies, without_bodies = [], []
    plain = _three_lists((above, 0.95), (None, 0.9), (None, 0.9), without_bodies, read=False)
    moved = _three_lists((above, 0.95), (None, 0.9), (own, 0.99), with_bodies)
    assert plain.kind == ANSWERED and not plain.kinds_asked and moved.kinds_asked and not moved.kinds
    for field in ("kind", "program", "rows", "read_as", "mass", "mark", "sure", "pick", "runner_up", "listed_read_as", "listed_rows", "listed_answers", "probabilities",
                  "late", "late_asked", "late_probabilities", "late_read_as", "late_rows"):
        assert getattr(moved, field) == getattr(plain, field), field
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
                          {"number_range": lambda question: {_option(question, "between"): 0.85, NONE: 0.15},
                           "value": lambda question: {_option(question, "'50'"): 0.3, _option(question, "'59'"): 0.3, NONE: 0.3}})
    said, listed = _count_listed("how many people are in their 50s", PEOPLE, rule)
    assert [count for line, count in listed.items() if line.endswith("where Age is between 50 and 59")] == [3], listed     # 52, 59 and 50


COLD_DAYS = [["Day", "Temp"], ["2024-01-01", -7.0], ["2024-01-02", -3.0], ["2024-01-03", 2.0], ["2024-01-04", -12.5], ["2024-01-05", 0.0], ["2024-01-06", 4.5]]


def test_a_number_with_a_minus_sign_is_read_below_zero() -> None:
    """2026-12-24: "does every patient have a pregnancies over -1" read no number at all (the minus sign's hyphen hid its
    digits) and answered No by whether every line holds 1, and "colder than −5" read 5 (the generated sweep's second
    round: 11 of 15 questions about every line with a bound below zero wrong). The late reading reads a number written
    with a minus sign below zero, and the late list builds its conditions and checks. Contrast: the stock reading keeps
    the digits as written. Negative: a range's second end, a hyphenated word and a number's own hyphen state no number
    below zero."""
    from engine.program.semantics import fold
    from engine.program.words import _numbers, restated
    read = lambda text, late=True: {name.split(":", 1)[1] for name in (lambda out: (_numbers(fold(text), out, late), out)[1])({})}     # noqa: E731
    assert read("does every patient have a pregnancies over -1") == {"-1"} and read("does every patient have a pregnancies over -1", late=False) == set()
    assert read("days colder than \u22125") == {"-5"} and read("days colder than \u22125", late=False) == {"5"}
    assert read("a balance of -$1,200") == {"-1200"} and read("between -3 and +3") == {"-3", "3"}
    assert read("ages 18-30") == {"18"} and read("the top-5 players") == set() and read("covid-19 cases") == set() and read("5 - 3") == {"3", "5"}
    assert restated("over -1") and not restated("ages 18-30") and not restated("over 2,000")
    rule = _counting_rule({"form": "agg", "aggregate": "count", "comparison": "<", "answer_type": "count", "filter": "Temp"})
    said, listed = _count_listed("how many days had a temp below -5", COLD_DAYS, rule, name="Days")
    assert said.late_asked, "the late reading reads another number than the stock reading"
    assert [count for line, count in listed.items() if line.endswith("where Temp is below -5")] == [2], listed     # -7 and -12.5
    # both choices decide, and the late one at the higher mark: its answer is served (the likelier of two decided answers)
    assert said.late and said.rows == ((2,),) and said.read_as == 'the number of lines on "Days" where Temp is below -5', said.read_as
    said, listed = _count_listed("how many days had a temp below 5", COLD_DAYS, rule, name="Days")
    assert not said.late_asked and [count for line, count in listed.items() if line.endswith("where Temp is below 5")] == [6], listed


def test_a_time_by_the_twelve_hour_clock_is_the_time_a_cell_writes() -> None:
    """2026-12-22: "how many sales were made after 6 pm" read the amount 6 and kept every line above 0:06 (1,000 where
    279 is right). A time with am or pm is the hour and minutes a time cell writes (18:00), which a column of times
    reads as 18 * 60 (semantics.duration_seconds). Negative: a number with no am or pm is its amount."""
    from engine.program.words import _numbers
    read = lambda text: {name.split(":", 1)[1] for name in (lambda out: (_numbers(text, out, True), out)[1])({})}     # noqa: E731
    assert read("sales made after 6 pm") == {"1080"} and read("before 6:30 p.m.") == {"1110"} and read("by 11am") == {"660"}
    assert read("at 12 am") == {"0"} and read("at 12pm") == {"720"} and read("after 6:00PM".lower()) == {"1080"}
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
    assert [count for line, count in listed.items() if line.endswith("where Joined falls in m01 and Joined falls on a Saturday or Sunday")] == [2], listed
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
    state, questions, spans = part_record("names starting with A")
    assert state == {"question": "names starting with A"} and sorted(questions) == ["part_text", "text_part"] and "A" in spans.values()
    assert part_record("") == ({}, {}, {})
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


def _all_listed(question, rows, rule, name="Visits"):
    """(the answer, {read-as line: its rows}, the transport) of ``question`` over ``rows`` through the whole path: every
    reading of the late list where the choice was asked on it, else of the one list."""
    _use_fake_reader()
    prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook(rows, name=name)))
    transport = FakeTransport(rule)
    said = _with_transport(transport, lambda: answer(question, prepared, RequestTables(prepared.catalog)))
    return said, dict(zip(_late_lines(said), _late_rows(said))), transport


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
                                                       "hours_from", "hours_before", "hour_groups", "both_parts", "list_size",
                                                       "bound_multiple", "bound_deviations", "bound_within", "date_apart", "month_day", "group_gap", "taken_rows", "sheet_itself"]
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
        ("which shops have a total spend above 8", {"form": "show", "answer_type": "list", "shown": "Shop", "filter": "Spend", "comparison": ">"}, {"kept_groups": yes("g03")},
         'the different Shop on "Visits", each with a total of Spend above 8', (("Acme",), ("Crux",))),      # 13 and 9; Bolt 6, Dune 4
        ("where does Bolt rank among the shops by total spend",
         {"form": "rank", "entity": "group", "direction": "highest", "aggregate": "sum", "key": "Shop", "measure": "Spend", "filter": "Shop", "value": "'Bolt'", "answer_type": "number"},
         {"place_held": yes("k00"), "value_set": the_set("Shop = 'Bolt'")}, 'the rank of "Bolt" among the different Shop on "Visits" by total of Spend, the highest first', ((3,),)),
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
        ("how many cities have a name longer than 5 characters", {"form": "agg", "aggregate": "count", "answer_type": "count", "filter": "City", "comparison": ">"}, {"text_length": yes("l00")},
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
        plain, unread, plain_transport = _all_listed(question, VISITS, _counting_rule(wanted, {name: answered for name, answered in kind.items() if name.startswith("value")}))
        assert line not in unread, (question, "listed though the kinds call read none")
        # three lists: a kind's forms stand on the kinds list alone. The stock choice and the late one, where the late
        # list is another list, are asked the bodies they are asked with the kind read as none, whatever the kinds
        # call reads
        earlier = [sent for sent, offered in _choice_bodies(transport) if not any(line in text for text in offered)]
        assert said.kinds_asked and len(_choice_bodies(transport)) == 2 + said.late_asked and len(earlier) == 1 + said.late_asked, (question, len(_choice_bodies(transport)))
        assert sorted(earlier) == sorted(sent for sent, _offered in _choice_bodies(plain_transport)), (question, "the stock list or the late list moved with the kinds call")
        assert not plain.kinds_asked and line not in said.late_read_as and line not in (said.listed_read_as if not said.kinds else ()), (question, "a kind's form on an earlier list")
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
        ("what is the total of price times units", {"form": "agg", "aggregate": "sum", "answer_type": "number", "measure": "Units"},
         {"column_product": yes("t00")}, 'the total of Price times Units on "Visits"', ((52.0,),), sales),
        ("what is the average price weighted by units", {"form": "agg", "aggregate": "avg", "answer_type": "number", "measure": "Price"},
         {"column_product": yes("t01")}, 'the average of Price weighted by Units on "Visits"', ((52 / 19,),), sales),
    )
    for question, wanted, kind, line, rows, *sheet in more:
        sheet = sheet[0] if sheet else VISITS
        said, listed, transport = _all_listed(question, sheet, _counting_rule(wanted, kind))
        assert said.kinds_asked and listed.get(line) == rows and line in _late_lines(said)[:2], (question, _late_lines(said)[:3])
        assert line not in said.late_read_as and (said.kinds or line not in said.listed_read_as), (question, "a kind's form on an earlier list")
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
        assert line not in said.late_read_as and (said.kinds or line not in said.listed_read_as), (question, "a kind's form on an earlier list")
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
    assert listed.get(fell) == ((-0.72,),) and listed.get(rose) == ((2.5714285714285716,),), listed      # 25 without against 7 with
    assert set(_late_lines(said)[:2]) == {fell, rose}, _late_lines(said)[:3]
    ratio = 'the total of Spend on "Visits" where Member is "no", over the total of Spend on "Visits" where Member is "yes"'
    assert listed.get(ratio) == ((3.5714285714285716,),), "the ratio the reading call reads stays listed"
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
        assert line not in said.late_read_as and (said.kinds or line not in said.listed_read_as), (question, "a kind's form on an earlier list")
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
        assert line not in said.late_read_as and (said.kinds or line not in said.listed_read_as), (question, "a kind's form on an earlier list")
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
             ("how many times the lowest total spend of a shop is the highest", {"aggregate": "sum", "calc_op": "ratio", "measure": "Spend"}, "d01",
              'the highest total of Spend for each Shop on "Visits", over the lowest', ((3.25,),)),
             ("how many more visits had the busiest shop than the quietest", {"aggregate": "count", "calc_op": "difference"}, "d00",
              'the highest number of lines for each Shop on "Visits", minus the lowest', ((2,),)))
    for question, read, option, line, rows in cases:
        wanted = {"form": "calc", "answer_type": "number", "key": "Shop", **read}
        said, listed, transport = _all_listed(question, VISITS, _counting_rule(wanted, {"group_gap": yes(option)}))
        assert said.kinds_asked and listed.get(line) == rows and line in _late_lines(said)[:2], (question, _late_lines(said)[:3], listed.get(line))
        assert line not in said.late_read_as and (said.kinds or line not in said.listed_read_as), (question, "a kind's form on an earlier list")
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
        assert line not in said.late_read_as and (said.kinds or line not in said.listed_read_as), (question, "a kind's form on an earlier list")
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
        assert line not in said.late_read_as and (said.kinds or line not in said.listed_read_as), (question, "a kind's form on an earlier list")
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
        assert said.kinds_asked and listed.get(lines[0]) == rows and set(lines) <= set(_late_lines(said)[:len(lines) + 1]), (question, _late_lines(said)[:4])
        assert not any(line in said.late_read_as or (not said.kinds and line in said.listed_read_as) for line in lines), (question, "a kind's form on an earlier list")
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
    assert empty not in said.late_read_as and (said.kinds or empty not in said.listed_read_as), "a form of the kinds list"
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
        assert line not in said.late_read_as and (said.kinds or line not in said.listed_read_as), (question, "a kind's form on an earlier list")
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
    """The reading call (and the value-set call), the said, order, tie and kinds calls beside them (the order call's four
    questions: the first or last lines, a run, a median or standard deviation, a range between two numbers), then the
    choice call."""
    _use_fake_reader()
    prepared = _with_transport(FakeTransport(lambda *a: {}), lambda: prepare(_workbook()))
    question = "total amount for East"

    def rule(name, criteria_question, state):
        if name == "reading":
            first = next(option for option in criteria_question["criteria"] if option != NONE)
            return {first: 0.8}
        return _reading_rule(name, criteria_question, state)
    transport = FakeTransport(rule)
    said = _with_transport(transport, lambda: answer(question, prepared, RequestTables(prepared.catalog)))
    names = [list(body["questions"]) for body in transport.bodies]
    assert names[-1] == ["reading"] and ["said_above", "said_below"] in names and ["answer_places", "answer_unit", "figure_ratio", "figure_sign", "figure_size", "line_order", "line_run", "number_magnitude", "number_range", "rank_place", "series_figure"] in names and ["tie_rule"] in names and any("value" in called for called in names), names
    assert ["part_text", "text_part"] in names and ["weekday"] in names, "the part call and, on a workbook holding days, the weekday call"
    assert ["both_parts", "bound_deviations", "bound_multiple", "bound_within", "change_share", "column_pairs", "column_product", "column_relation", "date_extent", "either_rows", "group_average", "group_gap", "kept_groups", "month_day", "own_figure", "percentile_level", "place_held", "sheet_itself", "taken_numbers", "taken_rows", "text_length",
            "week_groups"] in names, "the kinds call, its three questions of days on a workbook holding days and its two of numbers on one holding two columns of them"
    assert len(names) in (8, 9), names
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
    assert list(transport.bodies[-1]["questions"]) == ["reading"], "the choice is the path's last call"
    assert not hasattr(given, "awaited") and not hasattr(llm, "JUDGE_TRANSPORT") and not hasattr(llm, "judge"), \
        "no other model is asked about an answer"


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
        if name.startswith("s") or "values" in state:     # the scale and group calls prepare asks beside the dates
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

    def compile_tab(tab, typed=None, groups=None, roles=None):
        if tab.name in compiled:
            gc.collect()
            held_then.append(sum(1 for o in gc.get_objects() if type(o) is TabModel and o.name == tab.name))
        compiled.append(tab.name)
        return held(tab, typed, groups, roles)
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
    assert compiled == ["Orders", "Stock", "Orders"] and compiles == {
        "program_compile_n": 1, "program_compile_again_n": 1, "program_compile_again_tabs": 1, "dates_typed": 3,
        "group_columns": 0}, (compiled, compiles)
    assert held_then == [0], held_then
    assert prepared.typed == typed and all(prepared.catalog.tables[0].days[0])


def test_digit_dates_ask_the_order_only_when_the_column_never_shows_it() -> None:
    rows = [["When", "Amount"], ["01/02/2024 12:00:00 AM", 1.0], ["03/04/2024 12:00:00 AM", 2.0], ["05/06/2024 12:00:00 AM", 3.0]]
    transport = FakeTransport(lambda name, question, state: {"date": 0.9} if name.startswith("c") else {"day": 0.8} if name == "order" else {})
    catalog = Catalog.from_model(compile_workbook(_workbook(rows)))
    typed = _with_transport(transport, lambda: typed_dates(catalog))
    assert typed["01/02/2024 12:00:00 AM"] == "2024-02-01" and [list(body["questions"]) for body in transport.bodies] == [["c000"], ["order"]]
    shown = [["When", "Amount"], ["01/02/2024 12:00:00 AM", 1.0], ["25/06/2024 12:00:00 AM", 2.0], ["05/06/2024 12:00:00 AM", 3.0]]
    transport = FakeTransport(lambda name, question, state: {"date": 0.9} if name.startswith("c") else {})
    catalog = Catalog.from_model(compile_workbook(_workbook(shown)))
    typed = _with_transport(transport, lambda: typed_dates(catalog))
    assert typed["01/02/2024 12:00:00 AM"] == "2024-02-01" and typed["25/06/2024 12:00:00 AM"] == "2024-06-25", "the 25 says the day comes first"
    assert len(transport.bodies) == 1, "no order question"
    year_first = [["When", "Amount"], ["1999/07/01", 1.0], ["2001/12/25", 2.0], ["2003/01/09", 3.0]]
    transport = FakeTransport(lambda name, question, state: {"date": 0.9} if name.startswith("c") else {})
    catalog = Catalog.from_model(compile_workbook(_workbook(year_first)))
    assert _with_transport(transport, lambda: typed_dates(catalog)) == {"1999/07/01": "1999-07-01", "2001/12/25": "2001-12-25", "2003/01/09": "2003-01-09"}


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


TESTS = [
    test_a_reading_that_leaves_out_stated_summaries_carries_the_group_questions_probability,
    test_a_questions_texts_never_wait_behind_a_background_encoding_on_the_endpoint,
    test_every_embedding_call_sees_the_requests_deadline, test_every_embedding_call_waits_for_its_lanes_bound,
    test_a_questions_texts_go_to_the_endpoint_as_small_calls_at_once,
    test_the_model_worker_runs_on_the_threads_its_process_set,
    test_the_reading_and_the_choice_read_a_small_workbook_whole,
    test_a_workbook_too_large_to_show_whole_is_shown_in_the_columns_its_readings_read,
    test_a_sources_similarity_is_read_on_bge_m3s_scale,
    test_a_warmed_reader_owns_its_weights_and_reads_the_same,
    test_a_candidates_probability_is_summed_over_the_same_answer, test_the_answer_is_served_by_the_reading_the_choice_preferred, test_an_answer_worded_like_another_is_warned_never_asked_back, test_ties_go_to_the_earlier_listing, test_the_marks_cuts_err_warn_and_answer,
    test_the_mark_not_the_choices_none_decides_an_answer_is_very_likely_wrong, test_nothing_listed_errs, test_the_top_group_and_its_figure_are_two_answers, test_answer_key_tells_rows_apart, test_the_hitab_grader_reads_the_gold_list_at_its_decimals, test_every_fresh_set_is_read_as_a_client_sends_its_workbooks,
    test_sheet_state_describes_every_column_with_three_examples, test_sheet_state_names_a_family_table_by_all_its_tabs, test_a_workbook_of_several_tabs_names_the_tab_in_view,
    test_reading_record_offers_each_slot_its_coordinates, test_written_day_questions_need_a_year_and_a_day_number,
    test_a_year_written_with_letters_offers_the_ten_or_hundred_years_it_begins, test_a_sheet_without_days_or_years_asks_no_period, test_a_list_of_numbers_is_read_from_each_rows_figure, test_a_label_holding_a_digit_is_no_number, test_the_fresh_grader_takes_a_right_answer_in_the_sheets_own_form, test_the_fresh_grader_reads_a_month_alone_in_the_year_the_question_fixes, test_the_fresh_grader_names_months_in_english_wherever_it_runs, test_the_stated_number_question_offers_the_fractions_a_share_is_compared_with, test_a_number_under_a_magnitude_is_read_at_its_size, test_a_stated_magnitude_is_read_in_the_unit_a_table_writes_its_figures_in, test_a_columns_value_that_stands_for_its_others_is_read_once_at_the_workbooks_loading, test_a_line_of_rates_headed_by_its_own_column_is_asked_and_set_apart, test_every_column_is_asked_its_groups_and_one_request_once, test_a_stated_summary_leaves_the_reading_request_of_a_question_naming_another_value_as_it_was, test_a_figure_asked_by_its_sign_compares_with_zero, test_a_fall_asked_by_its_size_and_a_figure_asked_as_times_another, test_the_order_call_reads_an_order_stated_for_ties, test_a_figure_asked_rounded_or_in_a_unit_is_stated_so, test_the_count_question_says_when_three_or_more_values_are_named, test_the_second_of_a_ranking_is_one_line_or_group, test_the_year_question_asks_for_a_comparison_not_the_year_of_the_rows, test_an_option_names_its_column_past_the_columns_state_lists, test_a_family_and_the_tabs_it_merges_hold_one_column, test_a_tables_section_is_offered_as_a_column_the_answer_may_show, test_a_measure_answer_names_the_peer_sets_behind_its_columns, test_two_years_a_measure_answer_reads_name_the_run_between_them, test_the_run_between_two_ends_the_question_states, test_fused_reading_reads_the_api_against_the_uniform_share_and_values_against_none,
    test_value_sets_ask_about_the_likeliest_values, test_a_question_naming_five_values_reads_them_as_one_set, test_choice_record_lists_each_candidate_with_its_answer_and_none,
    test_the_request_body_is_sorted_and_hashable, test_one_comparison_word_reads_two_numbers_as_two_bounds, test_a_decided_stock_answer_is_unmoved_by_late_evidence,
    test_a_late_answer_is_taken_only_after_an_undecided_stock_choice, test_the_likelier_of_two_decided_answers_is_served,
    test_a_kinds_answer_is_taken_only_where_neither_earlier_choice_decided,
    test_a_number_that_looks_like_a_year_is_an_amount_where_the_question_compares_with_it,
    test_a_number_with_an_s_glued_on_is_the_ten_numbers_it_begins, test_a_number_with_a_minus_sign_is_read_below_zero,
         test_a_time_by_the_twelve_hour_clock_is_the_time_a_cell_writes, test_days_of_the_week_are_a_period_of_any_week,
         test_a_part_of_a_text_is_a_condition_the_question_states, test_the_kinds_call_reads_the_kinds_of_question_the_language_had_no_form_for,
         test_the_kinds_call_reads_the_time_of_day,
         test_the_kinds_call_reads_a_bound_that_is_a_multiple_or_standard_deviations_of_a_figure,
         test_answer_reads_decodes_and_chooses_through_its_calls, test_said_spans_are_the_questions_own_words,
    test_said_words_join_the_reading_only_above_none, test_a_contained_word_reads_the_apis_term_for_it, test_an_either_or_is_answered_in_the_questions_words, test_an_answer_carries_one_of_four_marks_from_the_engine_alone,
    test_a_failed_call_reaches_the_caller,
    test_a_batch_another_run_is_writing_is_read_to_its_last_whole_line, test_packing_a_batch_again_keeps_what_was_packed, test_text_dates_are_typed_when_the_workbook_loads, test_dates_typed_on_one_tab_compile_that_tab_alone_again, test_digit_dates_ask_the_order_only_when_the_column_never_shows_it,
    test_months_under_a_years_heading_are_read_and_are_no_values, test_a_run_of_months_is_the_range_between_its_ends, test_two_years_under_between_are_one_range,
    test_the_dev_replay_runs_from_a_clean_clone,
    test_a_questions_encoding_runs_before_a_background_encoding, test_a_question_waiting_on_texts_in_flight_raises_their_job,
    test_a_texts_vector_is_computed_at_one_shape_whatever_is_read_beside_it,
    test_the_kinds_call_reads_a_figure_of_the_few_highest_or_lowest_numbers,
    test_the_kinds_call_reads_two_parts_of_one_column_and_a_lists_number_of_items,
    test_the_kinds_call_reads_the_highest_groups_figure_against_the_lowests,
    test_the_kinds_call_reads_a_figure_of_the_few_rows_another_column_picks,
    test_the_kinds_call_reads_a_question_of_the_sheet_itself,
    test_one_rule_says_which_tab_a_question_asks_about,
    test_a_column_only_another_tab_has_is_asked_of_that_tab,
    test_a_period_counted_from_the_day_a_question_is_asked_on_is_its_range_of_dates,
    test_a_line_the_question_does_not_ask_for_is_left_out_of_the_answer_served,
    test_a_line_the_question_does_not_ask_for_is_left_out_of_a_later_list_that_serves,
    test_a_date_without_a_year_is_one_near_the_day_the_question_is_asked_on,
    test_a_day_without_a_year_is_no_cell_of_another_year,
    test_a_question_that_writes_no_day_is_asked_as_before,
    test_a_day_held_both_kept_and_left_out_is_asked_about,
    test_the_side_calls_answer_shares_out_what_the_two_options_held,
    test_a_period_counted_from_a_day_is_the_calendars,
    test_a_question_that_says_its_day_is_answered_from_the_dates_it_counts_from_it,
    test_the_dated_set_holds_an_answer_to_the_period_asked,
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
