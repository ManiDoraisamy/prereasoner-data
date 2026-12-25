"""The messy-question benchmark's own contract: seeded workbooks, gold computed from them, a question that does not repeat a
column's name, and the grader's three verdicts. Hermetic: the benchmark itself runs by regress.run_messy."""
import re

from regress.messy_cases import STUDIED, Case, cases, grade, grade_case
from regress.messy_workbooks import BUILDERS, workbook


def test_workbooks_are_seeded():
    for name, build in BUILDERS.items():
        assert build() == workbook(name), name


def test_every_answer_is_computed_and_non_empty():
    every = cases()
    assert len(every) >= 190, len(every)
    for case in every:
        kind, gold = case.expected
        assert kind in ("scalar", "groups", "first", "rows", "money", "pairs"), case.question
        if kind == "scalar":
            golds = gold if isinstance(gold, list) else [gold]
            assert any(value for value in golds), case.question
        else:
            assert gold, case.question
    assert len({(case.workbook, case.question) for case in every}) == len(every)


def test_a_question_on_meaning_does_not_say_the_column():
    """A "column" or "value" question that spelled out the header it leans on would test nothing."""
    def words(text):
        return set(re.findall(r"[a-z]+", text.lower()))

    for case in cases():
        if case.family != "column":
            continue
        for table in workbook(case.workbook):
            for column in table["columns"]:
                header = words(column)
                if len(header) > 1:
                    assert not header <= words(case.question), (case.question, column)


def test_split_keeps_studied_workbooks_out_of_frozen():
    every = cases()
    assert {case.split for case in every} == {"dev", "frozen"}
    assert all(case.split == "dev" for case in every if case.workbook in STUDIED)
    frozen = [case for case in every if case.split == "frozen"]
    assert 50 <= len(frozen) <= 110, len(frozen)
    assert Case("orders", "total sales", ("scalar", 1), "plain").split == Case("deals", "total sales", ("scalar", 2), "plain").split


def test_grade():
    def answer(*rows):
        return {"result": {"rows": [list(row) for row in rows]}}

    assert grade(("scalar", 10), answer([10]))[0] == "right"
    assert grade(("scalar", [3, 10]), answer(["$10.00"]))[0] == "right"
    assert grade(("scalar", 10), answer([11]))[0] == "wrong"
    assert grade(("scalar", 3), answer(["a"], ["b"]))[0] == "wrong"


def test_a_one_number_answer_is_graded_by_its_figure():
    """Owner, 2026-12-08: grade the answer itself. A one-number answer was right where any number of its row matched
    the key (a year or a count beside the figure asked) and where a listing held as many lines as the key counts. It is
    right where the result's answer cell is the key, as every grader reads one (regress/answers.py, 2026-12-25): the
    first column of numbers, the same in every row that holds one. From 2026-12-08 until then it was the one row's last
    number, which read 17 as the answer of 1234.5 with a count of 17 beside it, while a model that writes its query is
    told to put the answer first and the engine gives a top group's figure first where the figure is asked
    (engine/program/execute.py arranged): a number standing first is the answer, a number after it supports it."""
    def answer(*rows):
        return {"result": {"rows": [list(row) for row in rows]}}

    assert grade(("scalar", 2), answer(["a"], ["b"]))[0] == "wrong", "a listing of two lines does not say 2"
    assert grade(("scalar", 5311000), answer([5311000, "2023"]))[0] == "right" and grade(("scalar", 2023), answer([5311000, "2023"]))[0] == "wrong", \
        "the year beside the figure is not the answer"
    assert grade(("scalar", 5311000), answer(["2023", 5311000]))[0] == "wrong", "the year is given first: it is the answer, the figure beside it"
    assert grade(("scalar", 83), answer(["LON", 83]))[0] == "right", "a label before the figure is not read"
    assert grade(("scalar", 1234.5), answer([1234.5, 17]))[0] == "right" and grade(("scalar", 17), answer([1234.5, 17]))[0] == "wrong"
    assert grade(("money", {"usd": 7}), answer([7, 12]))[0] == "right" and grade(("money", {"usd": 12}), answer([7, 12]))[0] == "wrong"
    assert grade(("scalar", 10), answer([10], [10]))[0] == "right" and grade(("scalar", 10), answer([10], [11]))[0] == "wrong", \
        "rows that all hold the one figure say it; rows of several figures are a listing"
    assert grade(("scalar", 10), {"clarify": True, "reason": "which one?"})[0] == "asked"
    assert grade(("scalar", 10), {"error": "boom"})[0] == "asked"
    assert grade(("groups", {"a": 1, "b": 2}), answer(["a", 1], ["b", 2], ["c", 3]))[0] == "right"
    assert grade(("groups", {"a": 1, "b": 2}), answer(["a", 1]))[0] == "wrong"
    assert grade(("first", ["x"]), answer(["x", 9], ["y", 1]))[0] == "right"
    assert grade(("first", ["x"]), answer(["y", 9], ["x", 1]))[0] == "wrong"
    assert grade(("rows", 2), answer(["x"], ["y"]))[0] == "right"
    assert grade(("money", {"usd": 5, "inr": 80}), answer(["usd", 5], ["inr", 80]))[0] == "right"
    assert grade(("money", {"usd": 5, "inr": 80}), answer([85]))[0] == "wrong"
    assert grade(("money", {"usd": 5}), answer([5]))[0] == "right"
    assert grade(("pairs", {("a", "usd"): 5, ("a", "inr"): 80}), answer(["a", "usd", 5], ["a", "inr", 80]))[0] == "right"
    assert grade(("pairs", {("a", "usd"): 5, ("a", "inr"): 80}), answer(["a", 85]))[0] == "wrong"


def test_the_review_accepts_readings_and_replaces_two_keys():
    """The review of 2026-11-28: 27 dev questions take a reading as good as the key's beside it, two keys that accepted a
    wrong answer are replaced, a breakdown by year can be graded, and a whole-number key is exact (213 took 212 and 214
    within 0.5%). Each accepted reading is computed from the rows; the key alone is still graded."""
    def answer(*rows):
        return {"result": {"rows": [list(row) for row in rows]}}

    dev = {case.question: case for case in cases() if case.split == "dev"}
    assert sum(bool(case.also) for case in dev.values()) == 32 and {question for question, case in dev.items() if case.instead} == {
        "how many will drop off at the end of their billing cycle", "which payer covers the most visits"}
    payer = dev["which payer covers the most visits"]
    assert "None" in payer.expected[1] and grade(payer.expected, answer(["None", 9]))[0] == "right", "the key as written took the visits with no insurer"
    assert grade_case(payer, answer(["None", 9]))[0] == "wrong" and grade_case(payer, answer([payer.also[0][1][0], 9]))[0] == "right"
    assert grade_case(payer, answer(["None", 9]), key_alone=True)[0] == "right"
    opted = dev["how many people opted in to our emails"]
    people = opted.also[0][1]
    assert people != opted.expected[1] and grade_case(opted, answer([people]))[0] == "right" and grade_case(opted, answer([opted.expected[1]]))[0] == "right"
    assert grade_case(opted, answer([people]), key_alone=True)[0] == "wrong"
    assert grade(("scalar", 213), answer([212]))[0] == "wrong" and grade(("scalar", 213), answer([213.0]))[0] == "right"
    assert grade(("scalar", 56.41095), answer([56.4]))[0] == "right", "a key with a fraction keeps its tolerance"
    churn = dev["churn by year"]
    labels = {str(year): value for year, value in churn.expected[1].items()}
    assert grade(churn.expected, answer(*[[int(year), value] for year, value in labels.items()]))[0] == "right", "a breakdown by year reads each row's first cell"
    assert grade(churn.expected, answer(*[[int(year), value + 1] for year, value in labels.items()]))[0] == "wrong"


def test_a_question_asking_for_the_items_takes_them_listed():
    """"orders that havent gone out yet" asks for the orders: the review's independent answer, written without the key,
    listed the 493 rows the key counts. Those four questions take the rows listed beside the count; a count question
    ("how many items need reordering") still takes only its figure."""
    def answer(count):
        return {"result": {"rows": [[f"#{at}"] for at in range(count)]}}

    dev = {case.question: case for case in cases() if case.split == "dev"}
    orders = dev["orders that havent gone out yet"]
    assert orders.expected == ("scalar", 493) and grade_case(orders, answer(493))[0] == "right"
    assert grade_case(orders, answer(492))[0] == "wrong" and grade_case(orders, answer(493), key_alone=True)[0] == "wrong"
    assert sum(("rows", case.expected[1]) in case.also for case in dev.values() if case.expected[0] == "scalar") == 4
    reorder = dev["how many items need reordering"]
    assert grade_case(reorder, answer(reorder.also[0][1]))[0] == "wrong"


TESTS = [test_workbooks_are_seeded, test_every_answer_is_computed_and_non_empty, test_a_question_on_meaning_does_not_say_the_column,
         test_split_keeps_studied_workbooks_out_of_frozen, test_grade, test_a_one_number_answer_is_graded_by_its_figure,
         test_the_review_accepts_readings_and_replaces_two_keys, test_a_question_asking_for_the_items_takes_them_listed]


def main():
    failed = 0
    for test in TESTS:
        try:
            test()
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {test.__name__}: {exc}")
    print(f"messy benchmark: {len(TESTS) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
