"""The program path with the Decisions API in its two places (engine/program/answer.py, closed.py, stock.py, dates.py), on
small synthetic sheets. Hermetic: engine.llm.DECISIONS_TRANSPORT is a fake that answers each closed question by a rule
of the test's own, the stock reader's backbone is a fake whose vectors come from a text's hash (a phrase and a target of
the same text read alike), and nothing reaches a network, a model file or Postgres.

usage: python -X utf8 -m tests.test_answer"""
from __future__ import annotations

import hashlib
import time
import json
import math
import sys

import numpy as np

import engine.llm as llm
import engine.program.stock as stock
from engine.program.answer import ANSWERED, ERRED, WARNED, answer, prepare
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
    answers are read. A row that begins with a number reads as before, so a model told to put the answer first does."""
    import importlib.util
    if importlib.util.find_spec("pandas") is None:
        raise Skipped("needs pandas (the DataBench comparison); the evaluation installs it, the engine image does not")
    from regress import eval_sets
    answer = eval_sets.databench_answer
    assert answer([["Andre Drummond", "1247", "1247.0"], ["DeAndre Jordan", "1171", "1171.0"]], "list[number]") == "['1247.0', '1171.0']"
    assert answer([["Attractions", 12], ["Automotive", 41]], "list[number]") == "[12, 41]"
    assert answer([[1247, "Andre Drummond"], [1171, "DeAndre Jordan"]], "list[number]") == "[1247, 1171]"
    assert answer([["Attractions", 12], ["Automotive", 41]], "list[category]") == "['Attractions', 'Automotive']"
    assert answer([["Attractions", 12]], "number") == "Attractions" and answer([["Bench Press", "none"]], "list[number]") == "['Bench Press']"
    grade = eval_sets.databench_grader("list[number]", "[12, 41]", official=True)
    assert grade([["Attractions", 12], ["Automotive", 41]]) and not grade([["Attractions", 13], ["Automotive", 41]])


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
    assert not eval_sets.hitab_grader([52.1])([["eastern ontario", 52.1]])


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


def _two_lists(stock, late, bodies=None, evidence=True):
    """The answer to a question of two bounds over PEOPLE with the choice answered per list: ``stock`` and ``late`` each
    (a word of the option to pick or None for none, its probability). The late list is the one that holds the two
    bounds as two conditions; ``evidence``: whether the compared call reads the bounds at all. bodies: each choice
    call's state and question, as sent."""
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
    return _count_listed("how many people over 60 have a score above 240", PEOPLE, rule)[0]


def test_a_decided_stock_answer_is_unmoved_by_late_evidence() -> None:
    """Two lists, stock first (owner, 2026-12-23). Until then every form's candidates entered the one list the choice
    was asked about, and the mark was fitted on the lists before them: on the keep gate of the forms a table's own
    columns invite, 7 of 10 harmful events were another candidate picked on a changed list (four of them in place of
    a right answer already shown as correct) and 2 a mark moved on a program the forms did not change (beat-frontier
    REVIEW2). The stock list is asked first and a decided answer stands: the same answer, reading, mark, kind, list
    and probabilities as with no late evidence, whatever the late choice says, and the stock choice's body holds no
    late candidate. Negative: an undecided stock answer is where the late list is read (the next test)."""
    above = "where Score is above Age"
    with_bodies, without_bodies = [], []
    plain = _two_lists((above, 0.95), (None, 0.9), without_bodies, evidence=False)
    assert plain.kind == ANSWERED and not plain.late, (plain.kind, plain.mark)
    moved = _two_lists((above, 0.95), ("where Age is above 60 and Score is above 240", 0.99), with_bodies)
    assert moved.late_asked and not moved.late, "the choice was asked on the late list, and the stock answer stands"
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


# --------------------------------------------------------------------------------------------------------- the path
def test_answer_reads_decodes_and_chooses_through_its_calls() -> None:
    """The reading call (and the value-set call), the said, order and tie calls beside them (the order call's four questions:
    the first or last lines, a run, a median or standard deviation, a range between two numbers), then the choice call."""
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
    assert len(names) in (7, 8), names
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
    made. This checks Decision coverage for 1,342 dev questions and 91 demo questions. Full replay also requires
    the source datasets and text vectors."""
    from regress import eval_sets
    from regress.run_dev_decisions import SETS, reference
    sizes = {"messy": 120, "wtq": 300, "databench": 300, "freshdev": 622, "demo": 91}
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
    test_the_mark_not_the_choices_none_decides_an_answer_is_very_likely_wrong, test_nothing_listed_errs, test_answer_key_tells_rows_apart, test_the_hitab_grader_reads_the_gold_list_at_its_decimals, test_every_fresh_set_is_read_as_a_client_sends_its_workbooks,
    test_sheet_state_describes_every_column_with_three_examples, test_sheet_state_names_a_family_table_by_all_its_tabs, test_a_workbook_of_several_tabs_names_the_tab_in_view,
    test_reading_record_offers_each_slot_its_coordinates, test_written_day_questions_need_a_year_and_a_day_number,
    test_a_year_written_with_letters_offers_the_ten_or_hundred_years_it_begins, test_a_sheet_without_days_or_years_asks_no_period, test_a_list_of_numbers_is_read_from_each_rows_figure, test_the_fresh_grader_takes_a_right_answer_in_the_sheets_own_form, test_the_fresh_grader_reads_a_month_alone_in_the_year_the_question_fixes, test_the_fresh_grader_names_months_in_english_wherever_it_runs, test_the_stated_number_question_offers_the_fractions_a_share_is_compared_with, test_a_number_under_a_magnitude_is_read_at_its_size, test_a_stated_magnitude_is_read_in_the_unit_a_table_writes_its_figures_in, test_a_columns_value_that_stands_for_its_others_is_read_once_at_the_workbooks_loading, test_a_line_of_rates_headed_by_its_own_column_is_asked_and_set_apart, test_every_column_is_asked_its_groups_and_one_request_once, test_a_stated_summary_leaves_the_reading_request_of_a_question_naming_another_value_as_it_was, test_a_figure_asked_by_its_sign_compares_with_zero, test_a_fall_asked_by_its_size_and_a_figure_asked_as_times_another, test_the_order_call_reads_an_order_stated_for_ties, test_a_figure_asked_rounded_or_in_a_unit_is_stated_so, test_the_count_question_says_when_three_or_more_values_are_named, test_the_second_of_a_ranking_is_one_line_or_group, test_the_year_question_asks_for_a_comparison_not_the_year_of_the_rows, test_an_option_names_its_column_past_the_columns_state_lists, test_a_family_and_the_tabs_it_merges_hold_one_column, test_a_tables_section_is_offered_as_a_column_the_answer_may_show, test_a_measure_answer_names_the_peer_sets_behind_its_columns, test_two_years_a_measure_answer_reads_name_the_run_between_them, test_the_run_between_two_ends_the_question_states, test_fused_reading_reads_the_api_against_the_uniform_share_and_values_against_none,
    test_value_sets_ask_about_the_likeliest_values, test_a_question_naming_five_values_reads_them_as_one_set, test_choice_record_lists_each_candidate_with_its_answer_and_none,
    test_the_request_body_is_sorted_and_hashable, test_one_comparison_word_reads_two_numbers_as_two_bounds, test_a_decided_stock_answer_is_unmoved_by_late_evidence,
    test_a_late_answer_is_taken_only_after_an_undecided_stock_choice, test_a_number_that_looks_like_a_year_is_an_amount_where_the_question_compares_with_it,
    test_a_number_with_an_s_glued_on_is_the_ten_numbers_it_begins,
         test_a_time_by_the_twelve_hour_clock_is_the_time_a_cell_writes, test_days_of_the_week_are_a_period_of_any_week,
         test_a_part_of_a_text_is_a_condition_the_question_states,
         test_answer_reads_decodes_and_chooses_through_its_calls, test_said_spans_are_the_questions_own_words,
    test_said_words_join_the_reading_only_above_none, test_a_contained_word_reads_the_apis_term_for_it, test_an_either_or_is_answered_in_the_questions_words, test_an_answer_carries_one_of_four_marks_from_the_engine_alone,
    test_a_failed_call_reaches_the_caller,
    test_a_batch_another_run_is_writing_is_read_to_its_last_whole_line, test_packing_a_batch_again_keeps_what_was_packed, test_text_dates_are_typed_when_the_workbook_loads, test_dates_typed_on_one_tab_compile_that_tab_alone_again, test_digit_dates_ask_the_order_only_when_the_column_never_shows_it,
    test_months_under_a_years_heading_are_read_and_are_no_values, test_a_run_of_months_is_the_range_between_its_ends, test_two_years_under_between_are_one_range,
    test_the_dev_replay_runs_from_a_clean_clone,
    test_a_questions_encoding_runs_before_a_background_encoding, test_a_question_waiting_on_texts_in_flight_raises_their_job,
    test_a_texts_vector_is_computed_at_one_shape_whatever_is_read_beside_it,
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
