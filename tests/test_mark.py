"""The mark: the fitted formula's probability that an answer is right (engine/program/mark.py, engine/data/mark.json),
read over the reading call's and the choice call's own probabilities, its training (training/marks/fit.py) and its one
writer (training/marks/promote.py)."""
from __future__ import annotations

import json
import math
import sys
import tempfile
from pathlib import Path

from engine.named.names import NONE
from engine.program.mark import FEATURES, MARK, READING_SLOTS, MarkFormula, mark_features


def _committed():
    """The formula the repository serves, its global the one choose_answer reads."""
    from engine.program import mark
    mark._FORMULA = MarkFormula.load(Path(__file__).resolve().parents[1] / "engine" / "data" / "mark.json")
    return mark._FORMULA


def _reading(**torn):
    """A reading call's fields: every slot held firmly (0.97) but those in ``torn``, each split between two options."""
    fields = {}
    for slot in READING_SLOTS[:10]:
        if slot in torn:
            fields[slot] = {"first": torn[slot], "second": 1.0 - torn[slot] - 0.01, NONE: 0.01}
        else:
            fields[slot] = {"first": 0.97, "second": 0.02, NONE: 0.01}
    return fields


def test_the_mark_reads_how_firmly_the_question_was_read() -> None:
    """The mark was the choice's probability of the answer alone until 2026-12-12: an answer the choice gave 0.80 was
    likely correct whether the reading call had held every slot firmly or had been torn between two measures and two
    filters. The reading's own probabilities rank right answers above wrong ones beside the choice's (dev's 1,341
    answers out of fold by workbook: AUC 0.858 on the mass alone, 0.894 with them), so the formula reads them: the same
    choice over a torn reading is marked lower."""
    from engine.program.closed import choose_answer
    formula = _committed()
    choice = {"r00": 0.80, "r01": 0.15, NONE: 0.05}
    firm = formula.probability(mark_features(_reading(), choice, 0.80, 0.15))
    torn = formula.probability(mark_features(_reading(measure=0.5, filter=0.45), choice, 0.80, 0.15))
    assert torn < firm, (torn, firm)
    served_firm = choose_answer(choice, ["a", "b"], (), _reading())
    served_torn = choose_answer(choice, ["a", "b"], (), _reading(measure=0.5, filter=0.45))
    assert served_firm.mark == firm and served_torn.mark == torn
    # contrastive: one reading, the choice surer, the mark higher
    assert formula.probability(mark_features(_reading(), {"r00": 0.95, "r01": 0.04, NONE: 0.01}, 0.95, 0.04)) > firm


def test_the_cuts_split_the_mark_and_hold_their_order() -> None:
    from engine.program.closed import ANSWERED, ERRED, WARNED, choose_answer
    formula = _committed()
    assert 0 < formula.erred <= formula.flag <= formula.sure < 1
    reading = _reading()
    for p in (0.2, 0.5, 0.8, 0.99):
        choice = choose_answer({"r00": p, "r01": (1 - p) * 0.2, NONE: (1 - p) * 0.8}, ["a", "b"], (), reading)
        expected = ERRED if choice.mark < formula.erred else WARNED if choice.mark < formula.flag else ANSWERED
        assert choice.kind == expected and choice.sure == (expected == ANSWERED and choice.mark >= formula.sure), (p, choice)
        assert choice.pick == 0, "the likeliest answer is served whatever its mark"


def test_features_are_log_odds_with_a_flag_for_a_slot_not_asked() -> None:
    features = mark_features({"form": {"value": 0.9, NONE: 0.1}}, {"r00": 0.5, "r01": 0.5}, 0.5)
    assert list(features) == list(FEATURES)
    assert math.isclose(features["form_likeliest"], math.log(9)) and math.isclose(features["form_none"], -math.log(9))
    assert features["form_unasked"] == 0.0 and features["table_unasked"] == 1.0 and features["table_likeliest"] == 0.0
    assert math.isclose(features["choice_spread"], math.log(2)) and features["mass"] == 0.0 and features["runner_up"] < -13
    assert all(math.isfinite(value) for value in mark_features({"form": {"x": 1.0}}, {"r00": 1.0}, 1.0).values())


def test_a_formula_fitted_on_other_features_is_refused() -> None:
    held = json.loads(MARK.read_text(encoding="utf-8")) if MARK.exists() else json.loads(
        (Path(__file__).resolve().parents[1] / "engine" / "data" / "mark.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "mark.json"
        path.write_text(json.dumps({**held, "features": held["features"][::-1]}), encoding="utf-8")
        try:
            MarkFormula.load(path)
        except ValueError as error:
            assert "other features" in str(error)
        else:
            raise AssertionError("a formula over other features loaded")
        path.write_text(json.dumps({**held, "cuts": {"erred": 0.7, "flag": 0.5, "sure": 0.9}}), encoding="utf-8")
        try:
            MarkFormula.load(path)
        except ValueError as error:
            assert "ordered" in str(error)
        else:
            raise AssertionError("cuts out of order loaded")


def test_the_committed_formula_is_pinned_and_passed_its_gate() -> None:
    from engine.artifact_provenance import sha256_file
    from training.marks.promote import gate
    data = Path(__file__).resolve().parents[1] / "engine" / "data"
    manifest = json.loads((data / "weights_manifest.json").read_text(encoding="utf-8"))
    assert manifest["committed_artifacts"]["mark.json"]["sha256"] == sha256_file(data / "mark.json")
    held = json.loads((data / "mark.json").read_text(encoding="utf-8"))
    assert gate(held) == [], gate(held)
    worse = json.loads(json.dumps(held))
    worse["provenance"]["held_out"]["formula"]["unwarned_wrong"] = held["provenance"]["held_out"]["served"]["unwarned_wrong"] + 1
    assert any("unwarned_wrong" in problem for problem in gate(worse)), "a formula serving more wrong answers unwarned is refused"


def test_the_fit_reads_each_answers_one_reading_call() -> None:
    """The reading call asks the table slot only on a workbook of several tables: found by the form and table slots
    together, the fit read 392 of dev's 1,342 reading calls and marked the rest as if no slot were asked, while serving
    passes every answer's reading. It finds the one call asking the form slot, and refuses a question with none or two."""
    from training.marks.fit import reading_fields

    class Store:
        def __init__(self, calls):
            self.calls = calls

        def get(self, digest):
            return self.calls.get(digest)

    reading = {"answers": {"form": {"probabilities": {"value": 0.9, NONE: 0.1}}, "measure": {"probabilities": {"a": 1.0}}}}
    choice = {"answers": {"reading": {"probabilities": {"r00": 1.0}}}}
    store = Store({"r": reading, "c": choice})
    assert reading_fields(store, {"id": "q", "calls": ["c", "r"]}) == {"form": {"value": 0.9, NONE: 0.1}, "measure": {"a": 1.0}}
    for calls in (["c"], ["r", "r"]):
        try:
            reading_fields(store, {"id": "q", "calls": calls})
        except ValueError:
            continue
        raise AssertionError(f"{calls} read as one reading call")


TESTS = [
    test_the_mark_reads_how_firmly_the_question_was_read,
    test_the_cuts_split_the_mark_and_hold_their_order,
    test_features_are_log_odds_with_a_flag_for_a_slot_not_asked,
    test_a_formula_fitted_on_other_features_is_refused,
    test_the_committed_formula_is_pinned_and_passed_its_gate,
    test_the_fit_reads_each_answers_one_reading_call,
]


# The tests that serve an answer through engine/program/closed.py, which reads the stock reader's backbone: the public
# CI installs no torch.
NEEDS_TORCH = (test_the_mark_reads_how_firmly_the_question_was_read, test_the_cuts_split_the_mark_and_hold_their_order)


if __name__ == "__main__":
    import importlib.util
    failed = skipped = 0
    for test in TESTS:
        if test in NEEDS_TORCH and importlib.util.find_spec("torch") is None:
            skipped += 1
            print(f"SKIP {test.__name__}: needs torch (the engine image installs it)")
            continue
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as error:     # noqa: BLE001 - report every test
            failed += 1
            print(f"FAIL {test.__name__}: {type(error).__name__}: {error}")
    print(f"Mark: {len(TESTS) - failed - skipped} passed, {failed} failed, {skipped} skipped")
    sys.exit(1 if failed else 0)
