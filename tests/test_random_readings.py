"""No question ends in an engine error, whatever its closed questions are answered.

A made-up reader answers every closed question at random, those of the loading too, over invented workbooks of the shapes that
have broken the engine: tabs linked in chains and in rings, a sheet that can be laid out another way, lists in cells, lines that
last from one day to another, amounts in several currencies, numbers a question gives. It finds a reading that ends in an error
and an answer whose sheets break their contract (tests/test_datasets.py sheet_contract). It measures nothing: a real reader
reaches few of these readings, and a wrong answer is not looked at.

    python -m tests.test_random_readings                      the suite: one draw of every workbook
    python -m tests.test_random_readings --draws 12 [BOOK …]  the hunt, on the final commit before a keep gate is started (docs/TESTING.md)

One draw answers a closed question alike however often and in whatever order it is asked (``Drawn``), so a finding comes back.
"""
from __future__ import annotations

import argparse
import collections
import json
import random
import re
import sys
import time
import traceback
from dataclasses import replace

from engine.deterministic.context import analysis_execution_context
from engine.llm import LLMUnavailable
from engine.prepared import KeyLink, RequestLinks, scratch_database
from engine.program.closed import NONE
from engine.provenance import ProvenanceContext
from engine.tables import TableQuery
from tests.test_answer import FakeTransport, _use_fake_reader, _with_transport
from tests.test_connected import MONEY, _knowledgebase, _uploads_of
from tests.test_datasets import observe_execution, sheet_contract
from tests.test_sql_ast import _hermetic_planner

# {workbook: (its tabs, the column of each that names what the others name, None of a tab by itself; what is asked)}
BOOKS = {
    "goods": ([("Prices", ["Product", "Price", "Since"], [["Mug", 5, "2025-01-10"], ["Cap", 12, "2025-02-01"], ["Pen", 2, "2024-11-05"], ["Bag", 20, "2025-06-30"]]),
               ("Stock", ["Product", "On hand", "Shelf"], [["Cap", 40, "A1"], ["Mug", 130, "A2"], ["Bag", 8, "B1"], ["Pen", 500, "B2"]]),
               ("Forecast", ["Product", "Sales (thousands)", "Region"], [["Pen", 3.5, "North"], ["Bag", 1.25, "South"], ["Mug", 7, "North"], ["Cap", 2, "East"]]),
               ("Sales", ["Date", "Product", "Units"], [["2026-01-05", "Mug", 3], ["2026-01-06", "Cap", 1], ["2026-02-07", "Mug", 6], ["2026-02-09", "Bag", 2], ["2026-03-01", "Pen", 25]])],
              ["Product"] * 4,
              ["What did we take in sales altogether?", "Which products did we not sell in February?", "What would the forecast come to if it were 10% higher?", "How much stock do we hold of the products that cost more than 4?",
               "For each region, what do we hold?", "How long has the price of the Mug been the same?"]),
    "people": ([("Staff", ["Name", "Team", "Salary", "Started"], [["Ana Roe", "Care", 40000, "2019-04-01"], ["Ben Cox", "Sales", 52000, "2021-09-15"], ["Cy Dunn", "Care", 38000, "2023-01-09"], ["Di Lamb", "IT", 61000, "2018-06-30"]]),
                ("Scores", ["Name", "Score"], [["Di Lamb", 4.5], ["Ana Roe", 3.0], ["Cy Dunn", 5.0], ["Ben Cox", 2.5]]),
                ("Leave", ["Name", "From", "To", "Days"], [["Ana Roe", "2026-03-02", "2026-03-06", 5], ["Ben Cox", "2026-04-13", "2026-04-14", 2], ["Ana Roe", "2026-07-20", "2026-07-31", 10], ["Cy Dunn", "2026-08-03", "2026-08-07", 5]]),
                ("Pay (EUR k)", ["Name", "Bonus", "Car"], [["Ben Cox", 4.2, "yes"], ["Ana Roe", 1.5, "no"], ["Di Lamb", 6, "yes"], ["Cy Dunn", 0.8, "no"]])],
               ["Name"] * 4,
               ["What is the average salary of the people who scored above 3?", "Who took no leave?", "Who was away on 21 July 2026?", "What would each bonus be with 5% more?", "How long has Di Lamb worked here?",
                "Which team has the highest average score?"]),
    "shops": ([("Shops", ["Shop", "City", "Target"], [["S1", "Paris", 900], ["S2", "Lyon", 700], ["S3", "Osaka", 400], ["S4", "Tokyo", 650]]),
               ("Takings", ["Shop", "Amount", "Currency", "Day"], [["S1", 120.5, "EUR", "2026-11-17"], ["S3", 9000, "JPY", "2026-11-17"], ["S2", 80, "EUR", "2026-11-18"], ["S1", 60, "EUR", "2026-11-18"], ["S4", 15000, "JPY", "2026-11-18"]]),
               ("Costs", ["Shop", "Rent", "Currency"], [["S2", 50, "EUR"], ["S1", 75, "EUR"], ["S4", 8000, "JPY"], ["S3", 6000, "JPY"]]),
               ("Managers", ["Manager", "Shop", "Deputy"], [["Ida", "S1", "Joe"], ["Joe", "S2", "Kim"], ["Kim", "S3", "Lev"], ["Lev", "S4", "Ida"]])],
              ["Shop"] * 4,
              ["What are the total takings in US dollars?", "Which shops are over their target?", "If every rent rose by 10%, what would they come to in dollars?", "Which shops took nothing on 17 November?", "What is the rent of Ida's shop?",
               "Which shop took the most, in pounds?"]),
    "budget": ([("Budget", ["Item", "January", "February", "March"], [["Rent", 900, 900, 950], ["Food", 300, 280, 310], ["Travel", 40, 120, 60], ["Phone", 25, 25, 25]])],
               [None],
               ["If the rent went up by 10%, what would we spend in March?", "In how many months did we spend more than 290 on food?", "Which month cost us the most?", "What would the three months come to if every figure were 5% lower?",
                "What share of March went on rent?", "Did we spend more on travel every month?"]),
    "rota": ([("Rota", ["Shift", "Monday", "Tuesday", "Wednesday"], [["Early", "Ann, Bo", "Cy", "Ann"], ["Late", "Cy", "Ann, Di", "Bo"], ["Night", "Di", "Bo", "Cy, Di"]])],
             [None],
             ["Who works with Ann?", "How many shifts does Bo have?", "Which days does nobody but Cy work the early shift?", "If a shift pays 80, what does Di earn?", "Who works every day?"]),
    "projects": ([("Projects", ["Project", "People", "From", "To", "Budget"], [["Beacon", "Ann Lee, Bo Day", "2024-01-08", "2024-12-20", 12000], ["Delta", "Cy Fox", "2023-11-01", "", 8000],
                                                                             ["Harbour", "Ann Lee, Cy Fox", "2025-02-03", "2025-06-30", 5000], ["Mill", "Di Oak", "2024-05-01", "2024-08-31", 3500]])],
                 [None],
                 ["Which projects were running throughout 2024?", "Who has worked with Ann Lee?", "What was the budget of what was going on on 1 June 2024?", "How many projects had ended by March 2025?", "How long did Beacon take?",
                  "If each person on a project costs 500 a month, what does Harbour cost?"]),
    "league": ([("League", ["Pos", "Team", "Played", "Won", "Drawn", "Lost", "Goals"], [["1st", "Rovers", 10, 6, 2, 2, "18-9"], ["2nd", "City", 10, 5, 3, 2, "15-11"], ["3rd", "Vale", 10, 3, 1, 6, "9-16"], ["4th", "Orient", 10, 2, 4, 4, "8-14"]])],
               [None],
               ["With 3 points for a win and 1 for a draw, how many points does each team have?", "Is Vale ranked above or below 2nd?", "Which teams won more than they lost?", "What was the best position?", "How many goals did the top two score?",
                "Which team won exactly half its matches?"]),
    "invoices": ([("Invoices", ["No", "Customer", "Amount", "Due", "Paid on", "Note"], [["R-101", "Orr", "£1,200.00", "2026-10-31", "2026-10-29", ""], ["R-102", "Penn", "€890.00", "2026-11-15", "", "chased"],
                                                                                       ["R-103", "Orr", "£75.50", "2026-12-20", "", ""], ["R-104", "Quill", "$2,010.00", "2026-12-01", "2026-12-04", "late"]])],
                 [None],
                 ["Which invoices are overdue?", "What do the invoices come to in US dollars?", "What is still outstanding in pounds?", "Which column has the most empty cells, and what is 10% of that number?", "How many days late was R-104 paid?",
                  "What would the invoices come to with 20% tax on top?"]),
    "orders": ([("Orders", ["Order", "Customer", "Qty", "Unit price", "Discount %", "Shipping", "Unit cost"], [["K-1", "Ash", 4, 25, 10, 6, 14.5], ["K-2", "Birch", 2, 80, 0, 9.5, 51], ["K-3", "Cedar", 10, 12, 25, 6, 7.2],
                                                                                                                ["K-4", "Ash", 1, 150, 20, 12, 96], ["K-5", "Elm", 6, 18, None, 6, 10.8]])],
               [None],
               ["What is left of each order after the discount and the shipping?", "How much did we make in all once the discount, the shipping and the goods are paid for?", "Which order leaves us the most?",
                "How much more does Ash spend than Birch, after discount?", "On how many orders was the shipping more than a tenth of what the goods came to?", "What share of the price is profit on each order?"]),
}
SAID = (0.03, 0.06, 0.1, 0.15)               # how often a closed question is given an answer at all, draw by draw: a question says few things, and the search is long where more are said
FOLLOWED = 0.8                               # and one asked only because another was given an answer: which column a change is of, on the number it gives
LONG = 20.0                                  # seconds a question takes to be told of
DAY = "2026-11-20"                           # a day after every day the sheets name: its exchange rates alone change with it
RATES = {"EUR": (1.1231, 0.8517), "JPY": (0.006712, 0.005213), "GBP": (1.3187, 1.0), "USD": (1.0, 0.7583)}     # {code: what one is worth in dollars, in pounds} on DAY


def kind_of(name: str) -> str:
    """What sort of closed question a field of a call is: its name without the numbers that tell it from its like."""
    return re.sub("[0-9]+", "", name)


class Drawn:
    """A reader's answers drawn at random, each from the draw and the closed question itself alone, whatever was asked before
    it. ``first``: the sorts of question asked of a reader that says nothing; any other is asked because of an answer, and is
    answered more often than these. A choice between the listed readings holds one of them, holds one a little, or holds
    none: what is read of a sheet in every other layout only an undecided answer reaches."""

    def __init__(self, draw: str, said: float, first: frozenset[str] = frozenset()):
        self.draw, self.said, self.first = draw, said, first

    def __call__(self, name: str, question: dict, _state) -> dict[str, float]:
        chance = random.Random(f"{self.draw}|{name}|{question.get('instructions')}|{sorted(question['criteria'].items(), key=repr)!r}")
        options = [option for option in question["criteria"] if option != NONE]
        if name == "reading":
            decided = chance.random()
            return {options[0]: 0.8} if decided < 0.4 else {chance.choice(options): 0.7} if decided < 0.6 else {chance.choice(options): 0.3, NONE: 0.6}
        if not options or chance.random() > (self.said if kind_of(name) in self.first else FOLLOWED):
            return {NONE: 0.9} if NONE in question["criteria"] else {}
        if len(options) > 1 and chance.random() < 0.25:
            one, two = chance.sample(options, 2)
            return {one: 0.5, two: 0.4}
        return {chance.choice(options): 0.9}


class Wanting(Drawn):
    """A drawn reader that wants every figure in one currency, and answers a closed question alike whatever the amounts in it are."""

    def __init__(self, target: str, *args):
        super().__init__(*args)
        self.target = target

    def __call__(self, name: str, question: dict, state) -> dict[str, float]:
        if name == "convert":
            return {next(option for option, words in question["criteria"].items() if self.target in f"{option} {words}"): 0.97}
        return super().__call__(name, {**question, "instructions": without_amounts(str(question.get("instructions"))),
                                       "criteria": {option: without_amounts(str(words)) for option, words in question["criteria"].items()}}, state)


def without_amounts(text: str) -> str:
    """A text without the digits of the numbers it writes with decimals."""
    return re.sub(r"-?\d[\d,]*\.\d+(?:e-?\d+)?", "#", text)


class Silent:
    """A reader that says nothing, and the sorts of question it was asked."""

    def __init__(self):
        self.asked: set[str] = set()

    def __call__(self, name: str, question: dict, _state) -> dict[str, float]:
        self.asked.add(kind_of(name))
        return {NONE: 0.9} if NONE in question["criteria"] else {}


def keys_of(chance: random.Random, tabs, columns, shape: int) -> tuple[KeyLink, ...]:
    """The keys between a workbook's tabs, each tab's column a key into another tab's: a ring of all of them, a ring of three
    with the last a chain into it, a ring of two with a chain, or any; now and then a key into its own tab."""
    own = [at for at, column in enumerate(columns) if column is not None]
    order = own[:]
    chance.shuffle(order)
    if len(order) < 4:
        into = {}
    elif shape % 4 == 0:
        into = dict(zip(order, order[1:] + order[:1]))
    elif shape % 4 == 1:
        into = {order[0]: order[1], order[1]: order[2], order[2]: order[0], order[3]: order[0]}
    elif shape % 4 == 2:
        into = {order[0]: order[1], order[1]: order[0], order[2]: order[0], order[3]: order[2]}
    else:
        into = {one: chance.choice([other for other in order if other != one]) for one in order if chance.random() < 0.85}
    key = lambda one, two: KeyLink(tabs[one][0], columns[one], tabs[one][1].index(columns[one]), tabs[two][0], columns[two], tabs[two][1].index(columns[two]))     # noqa: E731
    out = [key(one, two) for one, two in into.items()]
    if any("Deputy" in heads for _name, heads, _rows in tabs) and chance.random() < 0.5:
        out.append(KeyLink("Managers", "Deputy", 2, "Managers", "Manager", 0))
    chance.shuffle(out)
    return tuple(out)


class Findings:
    """What the draws found: each engine error by where it was raised, each breach of the sheets' contract by its words."""

    def __init__(self):
        self.asked = self.answered = 0
        self.errors, self.broken = collections.defaultdict(list), collections.defaultdict(list)
        self.told: dict[tuple, str] = {}
        self.long: list[tuple[int, tuple]] = []

    def error(self, exc: Exception, of: tuple) -> None:
        frames = [frame for frame in traceback.extract_tb(exc.__traceback__) if "engine" in re.split(r"[\\/]", frame.filename)]
        kind = (type(exc).__name__, f"{re.split(r'[/]engine[/]', frames[-1].filename.replace(chr(92), '/'))[-1]}:{frames[-1].name}" if frames else "")
        self.errors[kind].append(of)
        self.told.setdefault(kind, "".join(traceback.format_exception(exc))[-2400:])

    def report(self) -> None:
        for (kind, at), of in sorted(self.errors.items()):
            print(f"  ERROR {kind} at {at}: {len(of)}, first {of[0]}\n{self.told[(kind, at)]}")
        for seconds, of in self.long:
            print(f"  long, {seconds} s: {of}")
        for words, of in sorted(self.broken.items(), key=lambda held: (-len(held[1]), held[0]))[:20]:
            print(f"  sheets, {len(of)}: {words}  first {of[0]}")


def ask(book: str, draw: int, reader: "Drawn | Silent", found: Findings, rates: "dict[str, tuple[float, float]] | None" = None) -> list[dict]:
    """One draw of a workbook: its questions, one after another, over one reading of it; every call's body. ``rates``: the
    exchange rates of DAY, on which the questions are asked."""
    tabs, columns, questions = BOOKS[book]
    chance = random.Random(f"{book}|{draw}")
    uploads = _uploads_of(*tabs)
    money = ()
    if book == "shops":
        asked_on = replace(MONEY, as_of=DAY) if rates else MONEY
        money = (replace(asked_on, tab="Takings", currency=2, date=3, measures=(1,)), replace(asked_on, tab="Costs", currency=2, date=None, measures=(1,)))
    links = RequestLinks({upload["name"]: tuple(upload["columns"]) for upload in uploads}, (), (), keys_of(chance, tabs, columns, draw), money)
    transport = FakeTransport(reader)
    _use_fake_reader()
    inner = TableQuery._serve_ast
    now = [("loading",)]

    def told(self, *args, **kwargs):
        """What serving makes an answer's error of, caught where it is raised."""
        try:
            return inner(self, *args, **kwargs)
        except LLMUnavailable:
            raise
        except Exception as exc:                                          # noqa: BLE001 — every engine error is a finding
            found.error(exc, now[0])
            raise
    TableQuery._serve_ast = told
    try:
        with scratch_database() as database, analysis_execution_context({"slug": "answer", "revision": 1}, "c_" + "0" * 32, execution_mode="verify"):
            _knowledgebase(database)
            database.connection.executemany('INSERT INTO knowledgebase."exchange_rate" VALUES (?, ?, ?, ?, ?)', [(code, DAY, *worth, DAY) for code, worth in (rates or {}).items()])
            database.connection.commit()
            database.link_with(lambda _tables: links)
            planner = _hermetic_planner()
            for question in questions:
                now[0] = (book, draw, question)
                found.asked += 1
                clock = time.time()
                with observe_execution() as evidence:
                    try:
                        response = _with_transport(transport, lambda: planner.serve([dict(upload) for upload in uploads], question))     # noqa: B023
                    except LLMUnavailable:
                        continue
                    finally:
                        if time.time() - clock > LONG:
                            found.long.append((round(time.time() - clock), now[0]))
                if not response.get("result"):
                    continue
                found.answered += 1
                shown = ProvenanceContext(uploads, uploaded_count=len(uploads)).decorate_response(response)
                for line in sheet_contract(shown, uploads, evidence=evidence):
                    found.broken[re.sub(r"[0-9.]+|\"[^\"]*\"", "#", line)[:160]].append(now[0])
    finally:
        TableQuery._serve_ast = inner
    return transport.bodies


def test_no_random_reading_ends_a_question_in_an_error(draws: int = 1, books: "list[str] | None" = None) -> Findings:
    """Keys that run in a ring ended a question in an error where a tab was in thousands: a question of a set read to judge a
    build met it, and that whole reading was lost for it (2026-12-29)."""
    found = Findings()
    for book in books or BOOKS:
        began = time.time()
        silent = Silent()
        ask(book, 0, silent, found)
        for draw in range(draws):
            ask(book, draw, Drawn(f"{book}|{draw}", SAID[draw % len(SAID)], frozenset(silent.asked)), found)
        print(f"  {book}: {found.asked} asked, {found.answered} answered, {sum(map(len, found.errors.values()))} errors of {len(found.errors)} kinds, {time.time() - began:.0f} s", flush=True)
    found.report()
    assert not found.errors, sorted(found.errors)
    return found


def test_one_draw_answers_a_question_alike_in_any_order() -> None:
    drawn = Drawn("goods|0", 1.0, frozenset({"form"}))
    asked = {"instructions": "which", "criteria": {"a": "one", "b": "two", NONE: "none"}}
    first = [drawn("form", asked, "") for _ in range(4)]
    assert all(one == first[0] for one in first) and set(first[0]) <= {"a", "b"}, first
    said = {tuple(sorted(Drawn(f"goods|{draw}", 1.0)("reading", asked, "").items())) for draw in range(40)}
    assert any(dict(one).get(NONE, 0) > 0.5 for one in said) and any(max(dict(one).values()) == 0.8 for one in said), "undecided choices are drawn beside decided ones"


def test_a_day_changes_nothing_a_question_is_asked_but_its_cents(draws: int = 2) -> None:
    """The amounts of a sheet without days are read at the exchange rate of the day a question is asked on, and their full
    digits stood in ten places of what the closed questions are asked, so one question was answered otherwise from one day to
    the next (tests/test_connected.py test_a_question_is_asked_alike_on_every_day). Whatever is read of the workbook of shops
    in pounds or in dollars, two days' rates ask the same closed questions but for the digits of amounts, and none ends in an
    error: a ranking of converted columns did, in the first version of that repair (2026-12-30)."""
    silent, moved = Silent(), 0
    ask("shops", 0, silent, Findings())
    for draw in range(draws):
        found, asked = Findings(), []
        for day in (1.0, 1.0043):
            reader = Wanting(("GBP", "USD")[draw % 2], f"shops|{draw}", SAID[draw % len(SAID)], frozenset(silent.asked))
            bodies = ask("shops", draw, reader, found, {code: (dollars * day, pounds * (2 - day)) for code, (dollars, pounds) in RATES.items()})
            asked.append(collections.Counter(json.dumps(body, ensure_ascii=False, sort_keys=True) for body in bodies))
        found.report()
        assert not found.errors, dict(found.errors)
        one, other = (collections.Counter(without_amounts(body) for body in calls.elements()) for calls in asked)
        assert one and one == other, [body[:600] for body in other - one][:2]
        moved += (asked[1] - asked[0]).total()
    assert moved, "the day's rates stand in no call: nothing is tested"


TESTS = [test_one_draw_answers_a_question_alike_in_any_order, test_no_random_reading_ends_a_question_in_an_error, test_a_day_changes_nothing_a_question_is_asked_but_its_cents]


def main(argv: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--draws", type=int, default=1, help="how many draws of each workbook")
    parser.add_argument("books", nargs="*", choices=[[], *BOOKS], help="the workbooks, all where none is named")
    args = parser.parse_args(argv)
    print("=== random readings: no question ends in an engine error ===")
    failed = 0
    for test in TESTS:
        try:
            test(args.draws, args.books) if test is test_no_random_reading_ends_a_question_in_an_error else test()
            print(f"  PASS  {test.__name__}")
        except Exception as exc:                                          # noqa: BLE001
            failed += 1
            print(f"  FAIL  {test.__name__}: {type(exc).__name__}: {str(exc)[:600]}")
    print(f"test_random_readings: {len(TESTS) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
