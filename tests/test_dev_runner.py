"""The dev replay's runner (regress/run_dev_decisions.py) refuses what would keep or total less than a whole set, and
never calls a model it is not recording (the third outside review, 2026-12-15, runner-checks-1215.py; each of these
failed on 19b06998 and on 5294ce14):

- ``--keep --ids NONEXISTENT`` wrote a reference of no question and exited 0, plain and ``--served``;
- a plain ``--resume`` over a saved miss and a saved error measured nothing ("n": 0) and reported parity;
- a replay without ``--record`` sent a retry body it did not hold to the retry model and kept the answer.

And the review of R1 on 04cf4798 (Y5, audit-resume.py): a resume over kept rows against an empty reference reported
parity, rows labelled "bogus" too, and a run that could keep messy and not freshdev kept messy alone.

Every store, write, model call and connection here is a fake; no socket opens."""
from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, mock_open, patch


def _offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise RuntimeError("offline test")


def _exercise(args, prior=()):
    """main() over two fake questions with every outside effect faked: (exit status, rows of each reference written,
    printed output)."""
    from regress import run_dev_decisions as dev
    from regress import run_public as public

    output = io.StringIO()
    saved = "\n".join(json.dumps(row) for row in prior)
    with contextlib.ExitStack() as stack:
        def mock(obj, name, **kwargs):
            return stack.enter_context(patch.object(obj, name, **kwargs))
        mock(dev, "items_of", return_value=[SimpleNamespace(id="a"), SimpleNamespace(id="b")])
        mock(dev, "reference", return_value={})
        mock(dev, "ServedEntry")
        mock(dev, "TableQuery")
        mock(dev.eval_sets, "CallStore")
        mock(dev.eval_sets, "use_vector_source", return_value=None)
        mock(dev.llm, "DECISIONS_TRANSPORT")
        mock(dev.llm, "QUERY_TRANSPORT")
        mock(public, "check_gate", return_value="permitted")     # an engine revision the gate permits
        writer = mock(dev, "keep_reference")
        mock(Path, "read_text", return_value=saved)
        mock(Path, "exists", return_value=bool(prior))
        mock(Path, "mkdir")
        mock(Path, "write_bytes")
        mock(Path, "write_text")
        stack.enter_context(patch("builtins.open", mock_open()))
        stack.enter_context(patch.object(sys, "argv", ["dev", "--sets", "messy", "--tag", "mocked", *args]))
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                status = dev.main()
            except SystemExit as exc:
                status = exc.code
    return status, [len(call.args[1]) for call in writer.call_args_list], output.getvalue().strip()


def test_keep_refuses_a_selection_of_the_set() -> None:
    """--keep with --ids (here naming no question) writes no reference and does not exit 0, plain and --served."""
    for mode in ([], ["--served"]):
        status, writes, output = _exercise([*mode, "--keep", "--ids", "NONEXISTENT"])
        assert not writes and status != 0, (mode, status, writes, output[-300:])
    print("  PASS  --keep refuses --ids, plain and served, and writes no reference")


def test_a_set_of_no_question_is_no_reference() -> None:
    """keep_reference refuses no rows; a read of no question is not whole (run_dev_decisions.whole), so neither path
    keeps it."""
    from regress import run_dev_decisions as dev

    try:
        dev.keep_reference("messy", [], folder=Path("unused"))
        raise AssertionError("a reference of no question was written")
    except SystemExit as refused:
        assert "no question" in str(refused), refused
    assert dev.whole([], [])["whole"] is False
    assert dev.whole([{"id": "a", "first": "answer", "level": "likely right"}], [SimpleNamespace(id="a")])["whole"] is True
    print("  PASS  a set of no question is never kept")


def test_resume_asks_a_saved_miss_and_error_again_and_totals_every_row() -> None:
    """A plain --resume over a saved miss and a saved error asks both again: it totals both rows and does not report
    parity with nothing measured."""
    prior = [{"id": "a", "error": None, "miss": "unrecorded", "label": "asked"}, {"id": "b", "error": "failed", "miss": None, "label": "asked"}]
    status, _writes, output = _exercise(["--resume"], prior)
    assert '"n": 0' not in output and '"n": 2' in output and status != 0, output[-600:]
    from regress import run_dev_decisions as dev
    kept = {"id": "c", "error": None, "miss": None, "label": "right"}
    assert dev.asked_again([*prior, kept]) == [kept]
    print("  PASS  a plain --resume asks a saved miss and error again and totals every row")


def test_a_replay_without_record_never_calls_the_retry_model() -> None:
    """QueryReplay without --record: a body the store lacks is a miss, never sent and never kept."""
    from regress import run_dev_decisions as dev

    store = Mock()
    store.get.return_value = None
    with patch.object(dev.llm, "QUERY_TRANSPORT", return_value={"usage": {}}) as send:
        retry = dev.QueryReplay(store)
        try:
            retry(b"{}")
            raise AssertionError("an unrecorded retry body was answered")
        except dev.ReplayMiss:
            pass
        assert not send.call_count and not store.keep.call_count, (send.call_count, store.keep.call_count)
        recording = dev.QueryReplay(store, record=True)
        recording(b"{}")
        assert send.call_count == 1 and store.keep.call_count == 1
    print("  PASS  a replay without --record never calls the retry model")


def test_a_resumed_row_is_compared_with_this_runs_reference() -> None:
    """Rows a resume keeps are compared with the reference of the run that resumes them: against an empty reference,
    two rows that matched their own run's are two mismatches, not parity."""
    prior = [{"id": key, "set": "messy", "label": "right", "reference_label": "right", "listed_answer": ["one"],
              "listed_right": [True], "choose_p": {"r00": 1.0}, "differs": [], "error": None, "miss": None} for key in ("a", "b")]
    status, _writes, output = _exercise(["--resume"], prior)
    assert status != 0 and '"mismatches": 2' in output and "NOT at parity" in output, output[-600:]
    from regress import run_dev_decisions as dev
    row = dict(prior[0])
    dev.compare(row, {"a": {"label": "right", "listed_answer": ["one"], "listed_right": [True], "choose_p": {"r00": 1.0}}}, "messy")
    assert row["differs"] == [] and row["reference_label"] == "right", row
    dev.compare(row, {}, "messy")
    assert row["differs"] == ["no reference outcome"] and "reference_label" not in row, row
    print("  PASS  a resumed row is compared with this run's reference")


def test_a_resume_refuses_a_label_it_never_writes() -> None:
    """A resumed file whose rows hold a label (plain) or an outcome (served) this runner never writes is refused, and
    nothing of it is totalled."""
    for mode, prior in (([], [{"id": key, "label": "bogus"} for key in ("a", "b")]),
                        (["--served"], [{"id": key, "first": "bogus", "final": "answer"} for key in ("a", "b")])):
        status, writes, output = _exercise([*mode, "--resume"], prior)
        assert status not in (0, None) and "never writes" in str(status) and not writes, (mode, status, output[-400:])
    print("  PASS  a resume refuses a label or an outcome it never writes, plain and served")


def test_a_runs_references_are_one_generation() -> None:
    """A run keeps every set it measured or none: one set that cannot be kept leaves the others' references as they
    were."""
    from regress import run_dev_decisions as dev

    keeps = [("messy", [{"id": "a"}], Path("unused"), dev.KEPT, ("h", None)), ("wtq", [{"id": "b"}], Path("unused"), dev.KEPT, ("h", None))]
    with patch.object(dev, "keep_reference") as writer, contextlib.redirect_stdout(io.StringIO()) as said:
        dev.keep_generation(keeps, ["freshdev"])
        assert not writer.call_count and "NOT kept any reference" in said.getvalue(), said.getvalue()
        dev.keep_generation(keeps, [])
        assert [call.args[0] for call in writer.call_args_list] == ["messy", "wtq"], writer.call_args_list
    print("  PASS  a run's references are kept as one generation, or none")


def _selection(probabilities, weights, answers=("right", "wrong")):
    """The selection the engine makes for two listed answers: closed.choose_answer's own decision over the choice's
    probabilities and what each candidate rests on, shaped as engine/tables.py TableQuery.select_query returns it (an
    erred decision's pick as ``erred``, an answered one's as ``selected``)."""
    from engine.program.closed import ERRED, WARNED, choose_answer

    decision = choose_answer(probabilities, list(answers), rests_on=weights)
    rows = tuple(((answer,),) for answer in answers)
    erred = decision.kind == ERRED
    return SimpleNamespace(selected=None if erred else decision.pick, erred=decision.pick if erred else None,
                           warned=decision.kind == WARNED, sure=decision.sure, confidence=decision.mark,
                           probabilities=dict(probabilities), rows=rows, answer=lambda at: rows[at],
                           pool=[SimpleNamespace(evidence=(f"reading {at}",)) for at in range(len(rows))]), decision


def _item(key="q"):
    return SimpleNamespace(id=key, grade=lambda result: result == [("right",)], alternate=None)


def test_the_replay_grades_the_engines_own_pick() -> None:
    """The twelfth outside review (2026-12-17): pick_right rebuilt the pick from the saved choice probabilities, and the
    engine's pick weighs each candidate by what it rests on, so 0.54 / 0.46 with the right answer resting on 0.81 (the
    engine serves the wrong one) against 0.90 (it serves the right one) counted no win and no loss. The replay saves
    the selection's own pick and grades that: one win, its reverse one loss; a pick of index zero is a pick; a tie is
    the engine's (the first listing); an empty listing has no pick; an erred answer's first answer is graded apart from
    its label "asked"; a record that saves no pick has none to grade; and the parity check sees a moved pick or mark."""
    from regress import run_dev_decisions as dev

    p = {"r00": 0.54, "r01": 0.46}
    before_selection, before_decision = _selection(p, (0.81, 1.0))
    after_selection, after_decision = _selection(p, (0.90, 1.0))
    assert (before_decision.pick, after_decision.pick) == (1, 0), (before_decision, after_decision)
    before = {"id": "q", **dev.selection_row(_item(), before_selection)}
    after = {"id": "q", **dev.selection_row(_item(), after_selection)}
    assert before["choose_p"] == after["choose_p"] and (before["pick"], after["pick"]) == (1, 0), (before, after)
    assert dev.pick_right(after) is True and dev.pick_right(before) is False
    won = dev.gate([after], {"q": before})
    assert (won["pick"], won["reference_pick"], won["wins"], won["losses"]) == (1, 0, 1, 0), won
    lost = dev.gate([before], {"q": after})
    assert (lost["pick"], lost["reference_pick"], lost["wins"], lost["losses"]) == (0, 1, 0, 1), lost

    tie_selection, tie_decision = _selection({"r00": 0.5, "r01": 0.5}, (1.0, 1.0), answers=("wrong", "right"))
    tie = dev.selection_row(_item(), tie_selection)
    assert tie["pick"] == tie_decision.pick == 0 and dev.pick_right(tie) is False, (tie, tie_decision)

    empty = SimpleNamespace(selected=None, erred=None, warned=False, sure=False, confidence=None, probabilities={"none": 1.0},
                            rows=(), answer=lambda at: (), pool=[])
    nothing = dev.selection_row(_item(), empty)
    assert nothing["pick"] is None and nothing["listed_answer"] == [] and dev.pick_right(nothing) is False, nothing
    assert nothing["label"] == "asked"

    rows = ((("right",),), (("wrong",),))
    erred = SimpleNamespace(selected=None, erred=0, warned=False, sure=False, confidence=0.05, probabilities={"r00": 0.3, "r01": 0.3, "none": 0.4},
                            rows=rows, answer=lambda at: rows[at], pool=[SimpleNamespace(evidence=("reading 0",)), SimpleNamespace(evidence=("reading 1",))])
    first_right = {"id": "e", "miss": None, "differs": [], **dev.selection_row(_item("e"), erred)}
    assert first_right["label"] == "asked" and first_right["pick"] == 0 and dev.pick_right(first_right) is True, first_right
    counts = {"n": 0, "misses": 0, "errors": 0, "mismatches": 0, "labels": {}, "reference_labels": {}, "levels": {}}
    dev.tally(counts, first_right)
    dev.tally(counts, {"id": "n", "miss": None, "differs": [], **nothing})
    assert counts["labels"] == {"asked": 2} and counts["asked_first_right"] == 1, counts

    try:
        dev.pick_right({"id": "old", "listed_answer": ["a"], "listed_right": [True], "choose_p": {"r00": 1.0}})
        raise AssertionError("a record without the saved pick was graded")
    except KeyError:
        pass

    moved = dict(after)
    dev.compare(moved, {"q": before}, "messy")
    assert any(reason.startswith("pick 0 vs 1") for reason in moved["differs"]), moved["differs"]
    assert any(reason.startswith("mark ") for reason in moved["differs"]), moved["differs"]
    same = dict(after)
    dev.compare(same, {"q": dict(after)}, "messy")
    assert same["differs"] == [], same["differs"]
    print("  PASS  the replay grades the engine's own pick, whatever the saved probabilities say")


def test_missing_choices_keep_pool_evidence_without_counting_a_loss():
    from engine.program.answer import observe_pool
    from engine.program.language import Agg, Col
    from engine.program.names import SUM
    from regress import run_dev_decisions as dev

    with observe_pool() as pool:
        pool.update(decoded=4, verified=3, programs=(Agg(SUM, Col("t0", 1), "t0"),),
                    rows=((("right",),),), catalog=None)
        with observe_pool() as other:
            assert other == {} and other is not pool
    evidence = dev.pool_evidence(_item(), pool)
    assert evidence["matching_indices"] == [0] and len(evidence["program_ids"][0]) == 64
    assert "rows" not in evidence and dev.pool_evidence(_item(), {}) == {}
    changed = dict(pool, programs=(Agg(SUM, Col("t0", 2), "t0"),))
    assert dev.pool_evidence(_item(), changed)["program_ids"] != evidence["program_ids"]
    right = {"id": "q", "pick": 0, "listed_right": [True], "label": "right"}
    missed = dict(id="q", miss="body", pool=evidence, pick=None, label="asked")
    error = dict(id="e", error="failed", pick=None, label="asked")
    empty = dict(id="empty", pick=None, listed_right=[], label="asked")
    rows = [missed, error, empty, dict(right, id="a"), dict(right, id="b")]
    held = {"q": right, "e": empty, "empty": right, "a": right}
    gate = dev.gate(rows, held)
    assert gate["paired"] == 2 and gate["both_right"] == gate["losses"] == 1, gate
    assert gate["unknown"] == 2 and gate["prior_right_unknown"] == gate["no_reference"] == 1, gate
    assert gate["pools_measured"] == 4 and gate["pools_matching"] == 3, gate
    assert gate["missing_choice_with_match"] == 1 and not dev.pick_right(missed)
    counts = dict(n=0, misses=0, errors=0, mismatches=0, labels={})
    dev.tally(counts, missed)
    assert counts["misses"] == 1 and counts["labels"] == {}


def test_typed_audit_separates_a_match_from_the_selected_operation():
    from regress.run_dev_decisions import calculation_status, _variant_tables, _workbook_evidence
    from engine.program.language import Col, Agg, Equals
    from engine.program.names import AVG, SUM
    scope = (Equals(Col("t0", 0), "blue"),)
    intended = Agg(SUM, Col("t0", 1), "t0", scope)
    accident = Agg(AVG, Col("t0", 1), "t0", scope)
    spec = {"program": {"type": "Agg", "function": SUM, "where": [{"type": "Equals", "value": "blue"}]}}
    pool = dict(search=SimpleNamespace(programs=[SimpleNamespace(program=intended)]), interpreted={},
                programs=[accident, intended], pick=0)
    assert calculation_status(pool, spec)["stage"] == "selection"
    assert calculation_status({**pool, "pick": 1}, spec)["stage"] == "selected"
    assert calculation_status(pool, dict(spec, bindings=["aggregate:sum"]))["stage"] == "interpretation"
    del pool["pick"]
    assert calculation_status(pool, spec)["stage"] == "choice_unmeasured"
    grid = [["Key", "Qty"], ["blue", 7], ["red", 20]]
    inputs = [dict(columns=grid[0], rows=grid[1:], grid={"rows": grid})]
    altered = _variant_tables(inputs, [dict(table=0, row=0, column=1, before=7, after=15),
                                       dict(table=0, column=1, rename="Volume"),
                                       dict(table=0, name="Reported total", append=[100, 100])])
    assert inputs[0]["grid"]["rows"] == [["Key", "Qty"], ["blue", 7], ["red", 20]]
    assert altered[0]["grid"]["rows"] == [["Key", "Volume", "Reported total"], ["blue", 15, 100], ["red", 20, 100]]
    result = {"formula": "=B2", "source_digest": "example"}
    _workbook_evidence(result, inputs, [[7]], {})
    assert result["workbook"] == "unmeasured"
    case = {"workbook": dict(result, rows=[[7]])}
    _workbook_evidence(result, inputs, [[7]], case)
    assert result["workbook"] == "agree"
    _workbook_evidence(result, altered, [[7]], case)
    assert result["workbook"] == "unmeasured"


def test_accuracy_requires_real_defaults_and_exact_pairs():
    from regress.run_public import _transitions, _outcomes
    from engine.tables import LIKELY_WRONG
    first = {"a": dict(kind="erred", engine=False, served=True, retry={"outcome": "right"}),
             "b": dict(kind="answered", level=LIKELY_WRONG, engine=True, served=True,
                       click={"outcome": "wrong"}, clicked=False)}
    after = _outcomes(first, {"a", "b"})
    report = _transitions({"a": (False, False, False), "b": (True, True, True)}, after)
    assert report["first"]["wins"] == 0 and report["default"]["wins"] == 1
    assert report["optional"]["losses"] == 1 and report["optional"]["wins"] == 1
    assert report["default"]["gap"] == 0 and report["optional"]["gap"] == 1
    for changes in ({"infra": True}, {"kind": "error"}, {"retry": None}, {"engine": 0}):
        try:
            _outcomes(dict(first, a=dict(first["a"], **changes)), {"a", "b"})
        except SystemExit:
            continue
        raise AssertionError("counted an incomplete evaluation")


def test_edited_workbooks_do_not_reuse_the_original_database():
    from engine.prepared import scratch_database, current_database
    from regress import run_dev_decisions as dev

    run = dev.variant_runner()
    seen = []
    def select(*args):
        seen.append(current_database())
        raise dev.ReplayMiss("offline")
    contract = {"variants": [{"name": "new tab", "edits": []}, {"name": "other", "edits": []}]}
    with scratch_database() as source:
        results = run(SimpleNamespace(select_query=select), SimpleNamespace(question="q"), [], None, contract)
        assert current_database() is source
        assert len(seen) == 2 and seen[0] is not seen[1] and all(db is not source and db is not None for db in seen)
        assert [r["stage"] for r in results] == ["choice_unmeasured", "choice_unmeasured"]


def test_typed_contract_uses_the_execution_comparisons():
    from regress.run_dev_decisions import _emitted_rows_agree, _satisfies
    from decimal import Decimal
    from engine.numeric import DecimalText
    def emitted(number):
        return DecimalText(Decimal(number))
    assert _emitted_rows_agree([[emitted("93.51000000000001"), emitted("7"), "002"]], [[93.51, 7, "002"]])
    assert _emitted_rows_agree([[emitted("76.51")]], [[76.51]])
    for a, b in (("2", "02"), ("02", 2), ("7", 7), (True, 1), ("1", True), (emitted("93.51001"), 93.51),
                 (emitted("9007199254740993"), 9007199254740992), ("NaN", 1.0), ("A", "a")):
        assert not _emitted_rows_agree([[a]], [[b]])
    assert _satisfies(dict(type="OneOf", values=["before 1920", "later"]),
                      dict(type="OneOf", values=["Before 1920", "Later"]))
    assert not _satisfies(dict(type="OneOf", values=["before 1920"]), dict(values=["before 1921"]))
    assert not _satisfies(dict(type="Col", table="A"), dict(table="a"))


def test_calibration_keeps_missing_and_abstention_denominators_separate():
    from regress.run_dev_decisions import ANSWERED, ERRED, calibration
    rows = [dict(kind=ANSWERED, pick=0, listed_right=[True], mark=1.),
            dict(kind=ANSWERED, pick=0, listed_right=[False], mark=.75),
            dict(kind=ERRED, pick=0, listed_right=[False], mark=.25),
            dict(kind=ERRED, pick=None), dict(miss="unrecorded")]
    report = calibration(rows)
    assert (report["scored"], report["unmarked"], report["unmeasured"]) == (3, 1, 1)
    assert report["unwarned_wrong"] == 1 and report["precision"] == report["coverage"] == .5
    assert report["brier"] == .625 / 3 and report["ece"] == 1 / 3
    assert report["bins"][9]["right"] == 1 and calibration([])["brier"] is None
    legacy = calibration([dict(label="right", mark=.99, listed_right=[True], choose_p={"r00": 1.})])
    assert legacy["scored"] == 0 and legacy["unmarked"] == 1 and legacy["brier"] is None


def test_row_order_is_a_bijection_of_physical_and_planner_rows():
    from regress.run_dev_decisions import _variant_tables
    from engine.tables import csv_table
    original = [csv_table("Key,Amount\nx,1\ny,3", "Data")]
    def changed(order):
        return _variant_tables(original, [{"table": 0, "row_order": order}])[0]
    assert changed("reverse")["grid"]["rows"][1:] == [["y", 3], ["x", 1]]
    assert changed([1, 0])["rows"] == [["y", 3], ["x", 1]]
    assert original[0]["rows"][0][0] == "x"
    for order in ([0], [1, 1], [True, False], [1, -1]):
        try:
            changed(order)
        except ValueError:
            continue
        raise AssertionError(order)


def test_named_source_edits_fail_closed_after_a_reorder_or_stale_value():
    from regress.run_dev_decisions import _variant_tables
    from engine.tables import csv_table
    tables = [csv_table("Key,Amount\na,4", name) for name in ("Other", "Source ")]
    change = {"sheet": "Source", "row": 0, "grid_row": 1, "column": 1, "before": 4, "after": 7}
    for ordered in (tables, list(reversed(tables))):
        result = _variant_tables(ordered, [change])
        assert [x["rows"][0][1] for x in result if x["grid"]["name"].strip() == "Source"] == [7]
        assert tables[1]["rows"][0][1] == 4
    for rows, edit in ((tables, dict(change, before=5)), (tables * 2, change)):
        try:
            _variant_tables(rows, [edit])
        except ValueError:
            continue
        raise AssertionError("an ambiguous or stale edit ran")


TESTS = [
    test_named_source_edits_fail_closed_after_a_reorder_or_stale_value,
    test_calibration_keeps_missing_and_abstention_denominators_separate,
    test_row_order_is_a_bijection_of_physical_and_planner_rows,
    test_typed_contract_uses_the_execution_comparisons,
    test_edited_workbooks_do_not_reuse_the_original_database,
    test_typed_audit_separates_a_match_from_the_selected_operation,
    test_accuracy_requires_real_defaults_and_exact_pairs,
    test_missing_choices_keep_pool_evidence_without_counting_a_loss,
    test_keep_refuses_a_selection_of_the_set,
    test_a_set_of_no_question_is_no_reference,
    test_resume_asks_a_saved_miss_and_error_again_and_totals_every_row,
    test_a_replay_without_record_never_calls_the_retry_model,
    test_a_resumed_row_is_compared_with_this_runs_reference,
    test_a_resume_refuses_a_label_it_never_writes,
    test_a_runs_references_are_one_generation,
    test_the_replay_grades_the_engines_own_pick,
]


def main() -> int:
    sys.addaudithook(_offline)
    failed = 0
    for test in TESTS:
        try:
            test()
        except Exception as error:     # noqa: BLE001 - every failure is reported, then counted
            failed += 1
            print(f"  FAIL  {test.__name__}: {type(error).__name__}: {error}")
    print(f"dev runner: {len(TESTS) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
