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
    """A formula names the facts it reads, among those the engine computes (FEATURES), each with its weight: one that
    names a fact this engine does not compute, or one twice, or holds another number of weights than facts, is refused.
    One fitted before a fact was read here names it not, and loads (tests/test_answer.py
    test_the_mark_reads_that_a_later_list_overrules_the_stock_pick)."""
    held = json.loads(MARK.read_text(encoding="utf-8")) if MARK.exists() else json.loads(
        (Path(__file__).resolve().parents[1] / "engine" / "data" / "mark.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "mark.json"
        for features, weights in ((held["features"] + ["a fact of another engine"], held["weights"] + [1.0]),
                                  (held["features"] + held["features"][:1], held["weights"] + [1.0]),
                                  (held["features"], held["weights"][:-1])):
            path.write_text(json.dumps({**held, "features": features, "weights": weights}), encoding="utf-8")
            try:
                MarkFormula.load(path)
            except ValueError as error:
                assert "FEATURES" in str(error), error
            else:
                raise AssertionError("a formula over other features loaded")
        path.write_text(json.dumps({**held, "cuts": {"erred": 0.7, "flag": 0.5, "sure": 0.9}}), encoding="utf-8")
        try:
            MarkFormula.load(path)
        except ValueError as error:
            assert "ordered" in str(error)
        else:
            raise AssertionError("cuts out of order loaded")


def test_a_formula_fitted_on_another_models_probabilities_is_refused() -> None:
    """A formula is fitted on one Decisions model's probabilities, and another model spreads its own otherwise: on
    Decision 2's, the formula fitted on Decision 1's marked 252 of dev's 1,338 answers very likely wrong (74 of them
    right) where it marks 109 on its own, and the engine would have served them so, each retried at once. The formula
    names its model, and the engine loads it under no other, nor one that names none; the one writer installs no
    candidate fitted on another model than the checkout asks."""
    from unittest.mock import patch

    from engine import config
    from training.marks.promote import gate
    held = json.loads((Path(__file__).resolve().parents[1] / "engine" / "data" / "mark.json").read_text(encoding="utf-8"))
    assert held["model"] == config.DECISIONS_MODEL, "the committed formula is fitted on the model this checkout asks"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "mark.json"
        path.write_text(json.dumps(held), encoding="utf-8")
        assert MarkFormula.load(path).erred == held["cuts"]["erred"]      # contrastive: its own model, loaded
        with patch.object(config, "DECISIONS_MODEL", "another-decisions-model"):
            try:
                MarkFormula.load(path)
            except ValueError as error:
                assert held["model"] in str(error) and "another-decisions-model" in str(error), error
            else:
                raise AssertionError("a formula fitted on another model's probabilities loaded")
            assert any("another-decisions-model" in problem for problem in gate(held)), "a formula of another model is installed"
        unnamed = {name: value for name, value in held.items() if name != "model"}
        path.write_text(json.dumps(unnamed), encoding="utf-8")
        try:
            MarkFormula.load(path)
        except ValueError as error:
            assert "no named model" in str(error), error
        else:
            raise AssertionError("a formula naming no model loaded")
        assert any("no named model" in problem for problem in gate(unnamed))


def test_the_engine_loads_the_formula_before_its_models() -> None:
    """Loaded only on the first answer (mark_formula), a formula fitted on another model would be found by an instance
    already serving, and every own-data answer on it would fail. The server loads it as a startup phase, before its
    models: such an instance never becomes ready, and the revision before it keeps serving."""
    source = (Path(__file__).resolve().parents[1] / "engine" / "server.py").read_text(encoding="utf-8")
    phase = source.index('startup_phase("mark formula", mark_formula)')
    assert phase < source.index('startup_phase("reasoner"'), "the formula is checked before the models load"


def _record(key: str, level: str, decisions: list[dict], pick_right: bool = True) -> dict:
    """A reference's record of one answered question, as the dev replay keeps it (regress/run_dev_decisions.py)."""
    return {"id": key, "level": level, "pick": 0, "listed_right": [pick_right], "list": "stock", "decided": decisions}


def _decision(listing: str, mass: float, right: bool, **stands) -> dict:
    """One list's decision in a record: the facts the mark read of it (every fact at nothing but its mass)."""
    return {"list": listing, "right": right, "alike": False, "differs": False, "fresh": False, "another": False, "form": "agg",
            "facts": {**{name: 0.0 for name in FEATURES}, "mass": mass, "overrules": float(stands.get("another", False))}, **stands}


def _references(folder: Path, records: list[dict]) -> None:
    import gzip

    from training.marks.fit import SETS
    folder.mkdir()
    for at, name in enumerate(SETS):
        rows = records if at == 0 else []
        rows = [*rows, {"id": f"{name}-unlisted", "level": "very_likely_wrong", "pick": None, "listed_right": [], "list": "stock", "decided": []}]
        with gzip.open(folder / f"{name}.jsonl.gz", "wt", encoding="utf-8") as sink:
            sink.write("".join(json.dumps(row) + "\n" for row in rows))


def test_a_refit_for_another_model_holds_the_counts_of_the_references_in_place() -> None:
    """Records made on another Decisions model carry the marks the formula in place gave them on the wrong scale (252
    very likely wrong among dev's answers on Decision 2, where the references in place hold 109): cuts holding the
    records' own counts would send 252 answers to their retry at once. The fit counts each mark in the references in
    place (--hold) and cuts the new model's out-of-fold probabilities to hold those, each answer read through the
    engine's own serving rule."""
    from unittest.mock import patch

    from training.marks import fit
    from training.marks.fit import LEVELS, cuts_holding, served, served_counts

    def records(levels: list[str]) -> list[dict]:
        return [_record(f"q{n}", level, [_decision("stock", 0.0, True)]) for n, level in enumerate(levels)]

    with tempfile.TemporaryDirectory() as folder, patch.object(fit, "workbooks", lambda: {}):
        in_place, moved = Path(folder) / "in_place", Path(folder) / "records"
        _references(in_place, records([LEVELS[0]] * 2 + [LEVELS[1]] + [LEVELS[2]] * 4 + [LEVELS[3]] * 3))
        _references(moved, records([LEVELS[0]] * 6 + [LEVELS[2]] + [LEVELS[3]] * 3))
        held, own = served_counts(in_place), served_counts(moved)
        assert [held[at] for at in range(4)] == [2, 1, 4, 3], "a question that listed nothing has no mark to count"
        assert own[0] == 6
        asked = fit.questions(moved)
        marks = {(at, 0): 0.05 + 0.1 * at for at in range(len(asked))}

        def levels(counts):
            given = served(asked, marks, cuts_holding(asked, marks, counts))
            return [sum(answer[0] == at for answer in given) for at in range(4)]

        assert levels(held) == [2, 1, 4, 3], "as many answers carry each mark as in the references in place"
        assert levels(own)[0] == 6, "the records' own counts are the wrong scale's"


def test_the_fit_reads_what_serving_read_through_the_serving_rule() -> None:
    """Until 2026-12-25 the fit rebuilt each answer's features from its recorded calls and saved probabilities, which
    were not serving's on any question the group call weighs (46 of dev's on 2026-12-17) and named no list. A record
    keeps every list asked with the facts the mark read of its decision; the fit reads those, each decision a row (the
    stock list's, a later list's of another program), and reads what is served through the engine's own rule: the late
    list's answer where the stock choice does not decide and the late one does, on another program."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from training.marks import fit

    late = _decision("late", 3.0, False, differs=True, fresh=True, another=True)
    same = _decision("late", 3.0, True)     # the stock pick's own program: never served as the late list's, and no row of the fit
    with tempfile.TemporaryDirectory() as folder, patch.object(fit, "workbooks", lambda: {}):
        _references(Path(folder) / "kept", [_record("a", "likely_correct", [_decision("stock", 2.0, True)]),
                                             _record("b", "likely_correct", [_decision("stock", -1.0, True), late]),
                                             _record("c", "likely_correct", [_decision("stock", 2.0, True), same])])
        asked = fit.questions(Path(folder) / "kept")
        assert [len(question["decisions"]) for question in asked] == [1, 2, 2]
        assert fit.features_of(asked[1]["decisions"][1])[-1] == fit.SCALE["overrules"] and fit.features_of(asked[0]["decisions"][0])[-1] == 0.0
        marks = {(0, 0): 0.9, (1, 0): 0.3, (1, 1): 0.95, (2, 0): 0.9, (2, 1): 0.95}
        cuts = SimpleNamespace(erred=0.1, flag=0.5, sure=0.99)
        given = fit.served(asked, marks, cuts)
        assert [(answer[2], answer[1]) for answer in given] == [("stock", True), ("late", False), ("stock", True)], given
        assert fit.served(asked, {**marks, (1, 1): 0.4}, cuts)[1][2] == "stock", "a late choice that does not decide serves nothing"
        assert fit.tally("as served", given)["unwarned_wrong"] == 1
        _references(Path(folder) / "old", [{"id": "a", "level": "likely_correct", "pick": 0, "listed_right": [True]}])
        try:
            fit.questions(Path(folder) / "old")
        except SystemExit as refused:
            assert "keeps no decision" in str(refused)
        else:
            raise AssertionError("a record that keeps no decision was fitted on")


def test_the_committed_formula_is_pinned_and_passed_its_gate() -> None:
    from engine.artifact_provenance import sha256_file
    from training.marks.promote import gate
    data = Path(__file__).resolve().parents[1] / "engine" / "data"
    manifest = json.loads((data / "weights_manifest.json").read_text(encoding="utf-8"))
    assert manifest["committed_artifacts"]["mark.json"]["sha256"] == sha256_file(data / "mark.json")
    held = json.loads((data / "mark.json").read_text(encoding="utf-8"))
    assert gate(held) == [], gate(held)
    worse = json.loads(json.dumps(held))
    passed = held["provenance"]["held_out"].get("bar") or held["provenance"]["held_out"]["served"]
    worse["provenance"]["held_out"]["formula"]["unwarned_wrong"] = passed["unwarned_wrong"] + 1
    assert any("unwarned_wrong" in problem for problem in gate(worse)), "a formula serving more wrong answers unwarned is refused"


def test_a_refit_is_held_to_the_promoted_formulas_out_of_fold_marks() -> None:
    """References replayed under a promoted formula hold its marks, in sample: a refit on answers pooled by their values
    (2026-12-12) marked out of fold 80 wrong answers unwarned, 14 right ones retried and 72 warned, against the promoted
    formula's own 81, 17 and 76 out of fold, and was refused for the references' in-sample 71, 9 and 63. It is held to
    the formula it replaces, out of fold; a refit worse than that is refused whatever the references' marks."""
    from training.marks.promote import gate
    data = Path(__file__).resolve().parents[1] / "engine" / "data"
    promoted = json.loads((data / "mark.json").read_text(encoding="utf-8"))
    before = promoted["provenance"]["held_out"]["formula"]
    refit = json.loads(json.dumps(promoted))
    refit["provenance"]["held_out"].pop("bar", None)
    refit["provenance"]["held_out"]["served"] = {name: max(0, before[name] - 9) for name in before}      # in sample
    refit["provenance"]["held_out"]["formula"] = {name: max(0, before[name] - 1) for name in before}
    assert gate(refit, promoted) == [], gate(refit, promoted)
    assert any("served marks" in problem for problem in gate(refit)), "a first formula's bar is its references' marks"
    refit["provenance"]["held_out"]["bar"] = before
    assert gate(refit) == [], "a promoted formula is held to the bar it passed"
    worse = json.loads(json.dumps(refit))
    worse["provenance"]["held_out"]["served"] = {name: before[name] + 9 for name in before}
    worse["provenance"]["held_out"]["formula"]["right_retried"] = before["right_retried"] + 1
    assert any("right_retried" in problem for problem in gate(worse, promoted)), "a refit retrying more right answers is refused"
    # a fit that records the promoted formula's features refitted on its own rows and folds is held to that: the
    # promoted formula's own scores are of the answers it was fitted on, which a change that adds answers leaves behind
    on_these = json.loads(json.dumps(refit))
    on_these["provenance"]["held_out"]["promoted features refitted"] = {name: before[name] - 2 for name in before}
    assert any("refitted on its rows" in problem for problem in gate(on_these, promoted)), gate(on_these, promoted)
    on_these["provenance"]["held_out"]["promoted features refitted"] = dict(on_these["provenance"]["held_out"]["formula"])
    assert gate(on_these, promoted) == []
    print("  PASS  a refit is held to the promoted formula's out-of-fold marks")


TESTS = [
    test_the_mark_reads_how_firmly_the_question_was_read,
    test_the_cuts_split_the_mark_and_hold_their_order,
    test_features_are_log_odds_with_a_flag_for_a_slot_not_asked,
    test_a_formula_fitted_on_other_features_is_refused,
    test_a_formula_fitted_on_another_models_probabilities_is_refused,
    test_the_engine_loads_the_formula_before_its_models,
    test_a_refit_for_another_model_holds_the_counts_of_the_references_in_place,
    test_the_committed_formula_is_pinned_and_passed_its_gate,
    test_a_refit_is_held_to_the_promoted_formulas_out_of_fold_marks,
    test_the_fit_reads_what_serving_read_through_the_serving_rule,
]




if __name__ == "__main__":
    failed = 0
    for test in TESTS:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as error:     # noqa: BLE001 - report every test
            failed += 1
            print(f"FAIL {test.__name__}: {type(error).__name__}: {error}")
    print(f"Mark: {len(TESTS) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
