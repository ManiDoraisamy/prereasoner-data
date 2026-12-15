"""The keep rule's own contract (regress/run_public.py gate, check_gate): a change to the engine is kept only on questions
never read, it is an accuracy gain only at a passed sign test, and the dev replay refuses to keep engine files no gate
record kept. Hermetic: a temporary git checkout stands for the repository."""
import json
import subprocess
import tempfile
from pathlib import Path

import regress.run_public as public


def held(wins, losses, before, after, questions=100, expected=100):
    return {"questions": questions, "expected": expected, "wins": wins, "losses": losses, "unmarked wrong": [before, after],
            "answered": [questions, questions], "errors": [0, 0]}


def test_a_change_that_wins_no_more_than_it_loses_elsewhere_is_not_kept():
    # 2026-12-05: four rules written from one fresh dev question each won 6 and lost 9 on the other sets
    verdict = public.gate_verdict({"a": held(6, 9, 40, 40), "b": held(0, 0, 10, 10)})
    assert verdict["verdict"] == "not kept", verdict


def test_more_unmarked_wrong_answers_are_not_kept_even_with_more_wins():
    verdict = public.gate_verdict({"a": held(5, 1, 40, 41)})
    assert verdict["verdict"] == "not kept", verdict


def test_unmarked_wrong_answers_are_weighed_as_a_share_of_the_answered():
    """The owner, 2026-12-14 ("use a rate"): the larger upload limits answered 106 questions the gate's base refused,
    80 of them right, and were rejected because the count of unmarked wrong answers rose (29 -> 45) though no answer was
    lost. The share of answered questions decides: the same change is kept where that share does not rise, and refused
    where answering more brings a larger share of unmarked wrong answers; equal answered questions weigh as the count."""
    newly_read = {**held(80, 0, 29, 45, questions=368, expected=368), "answered": [262, 368]}     # 11.1% -> 12.2%
    assert public.gate_verdict({"a": newly_read})["verdict"] == "not kept"
    well_marked = {**held(80, 0, 29, 38, questions=368, expected=368), "answered": [262, 368]}    # 11.1% -> 10.3%
    verdict = public.gate_verdict({"a": well_marked})
    assert verdict["verdict"] == "an accuracy gain" and verdict["answered"] == [262, 368], verdict
    assert verdict["unmarked wrong share"] == [round(29 / 262, 4), round(38 / 368, 4)], verdict
    assert public.gate_verdict({"a": held(5, 1, 40, 41)})["verdict"] == "not kept"     # equal answered: the count itself


def test_an_error_is_no_answer_the_rate_can_weigh():
    """The 2026-12-15 review: an unmarked wrong answer that became an error left both the wrong answers and the answered
    ones, so 1 of 10 became 0 of 9 and a change that won nothing was kept. A set holding an error, on either side, is
    asked again before judging, as the judge half's served errors are; a set with no answered count is refused."""
    erred = {**held(0, 0, 1, 0, questions=10, expected=10), "answered": [10, 9], "errors": [0, 1]}
    for sets in ({"a": erred}, {"a": {**erred, "answered": [9, 10], "unmarked wrong": [0, 1], "errors": [1, 0]}}):
        try:
            public.gate_verdict(sets)
        except SystemExit as refused:
            assert "errors" in str(refused) and "--redo-errors" in str(refused), refused
        else:
            raise AssertionError("a set holding an error was judged")
    unrecorded = {key: value for key, value in held(1, 0, 4, 4).items() if key != "answered"}
    try:
        public.gate_verdict({"a": unrecorded})
    except SystemExit as refused:
        assert "answered" in str(refused), refused
    else:
        raise AssertionError("a set with no answered count was judged on its question count")
    assert public.gate_verdict({"a": {**erred, "answered": [10, 10], "errors": [0, 0]}})["verdict"] == "kept, no accuracy gain claimed"


def test_a_level_change_is_kept_without_claiming_a_gain():
    verdict = public.gate_verdict({"a": held(2, 2, 40, 40), "b": held(1, 0, 5, 4)})
    assert verdict["verdict"] == "kept, no accuracy gain claimed", verdict
    assert (verdict["wins"], verdict["losses"], verdict["unmarked wrong"]) == (3, 2, [45, 44])


def test_churn_is_not_kept():
    # review of 2026-12-06: a rule that won 2 and lost 2 on the gate's sets had been kept; answers moved both ways with
    # no net win are noise, and each such change lands code that moves answers at random
    assert public.gate_verdict({"a": held(2, 2, 40, 40)})["verdict"] == "not kept"
    assert public.gate_verdict({"a": held(0, 0, 40, 39)})["verdict"] == "kept, no accuracy gain claimed"
    assert public.gate_verdict({"a": held(0, 0, 40, 40)})["verdict"] == "kept, no accuracy gain claimed"


def test_what_production_serves_is_reported():
    verdict = public.gate_verdict({"a": held(1, 0, 40, 40), "judge half": {**held(0, 0, 30, 30), "served right": [130, 128]}})
    assert verdict["served right"] == [130, 128] and verdict["verdict"] == "kept, no accuracy gain claimed", verdict


def test_an_accuracy_gain_needs_the_sign_test():
    assert public.gate_verdict({"a": held(9, 1, 40, 40)})["verdict"] == "an accuracy gain"
    assert public.gate_verdict({"a": held(4, 1, 40, 40)})["verdict"] == "kept, no accuracy gain claimed"


def test_a_set_not_read_whole_keeps_nothing():
    verdict = public.gate_verdict({"a": held(9, 0, 40, 30, questions=99)})
    assert verdict["verdict"] == "not kept" and not verdict["every set whole"], verdict


def test_the_judge_half_is_counted_from_two_reads():
    with tempfile.TemporaryDirectory() as folder:
        base, candidate = Path(folder) / "a.jsonl", Path(folder) / "b.jsonl"
        rows = [("q1", True, True, "likely_correct"), ("q2", False, False, "likely_correct"), ("q3", True, True, "very_likely_correct")]
        base.write_text("".join(json.dumps({"id": i, "first": "answer", "first_right": r, "final_right": f, "level": lv}) + "\n" for i, r, f, lv in rows), encoding="utf-8")
        rows = [("q1", False, True, "likely_wrong"), ("q2", True, True, "likely_correct"), ("q3", True, True, "very_likely_correct")]
        candidate.write_text("".join(json.dumps({"id": i, "first": "answer", "first_right": r, "final_right": f, "level": lv}) + "\n" for i, r, f, lv in rows), encoding="utf-8")
        counts = public.judge_counts(base, candidate)
    assert counts["right"] == [2, 2] and counts["wins"] == 1 and counts["losses"] == 1, counts
    assert counts["unmarked wrong"] == [1, 0] and counts["served right"] == [2, 3] and counts["answered"] == [3, 3], counts


def test_a_judge_read_holding_a_served_error_is_not_judged():
    """A served error is the run's (a refused database connection), not the engine's answer: counted as a loss it decided
    the tie order's verdict (2026-12-13), so a read holding one is asked again before it is judged."""
    with tempfile.TemporaryDirectory() as folder:
        base, candidate = Path(folder) / "a.jsonl", Path(folder) / "b.jsonl"
        base.write_text(json.dumps({"id": "q1", "first": "answer", "first_right": True, "final_right": True, "level": "likely_correct"}) + "\n", encoding="utf-8")
        candidate.write_text(json.dumps({"id": "q1", "first": "error", "first_right": False, "final_right": False, "level": None, "why": "served error"}) + "\n", encoding="utf-8")
        try:
            public.judge_counts(base, candidate)
        except SystemExit as refused:
            assert "served errors" in str(refused) and "--resume" in str(refused), refused
        else:
            raise AssertionError("a read with a served error was judged")
        candidate.write_text(json.dumps({"id": "q1", "first": "error", "first_right": False, "final_right": False, "level": "very_likely_wrong", "why": "no rows"}) + "\n", encoding="utf-8")
        assert public.judge_counts(base, candidate)["losses"] == 1     # an answer of no rows is the engine's own


def _git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def test_keeping_changed_engine_files_needs_their_gate_record():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "engine").mkdir()
        (root / "engine" / "rule.py").write_text("RULE = 1\n", encoding="utf-8")
        _git(root, "init", "-q")
        _git(root, "add", ".")
        _git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base")
        public.check_gate(None, root)     # the engine as HEAD holds it: nothing to judge
        (root / "engine" / "rule.py").write_text("RULE = 2\n", encoding="utf-8")
        for record, refused in ((None, True), ({"engine_hash": "other", "verdict": "an accuracy gain"}, True),
                                ({"engine_hash": public.engine_hash(root), "verdict": "not kept"}, True),
                                ({"engine_hash": public.engine_hash(root), "verdict": "kept, no accuracy gain claimed"}, False)):
            path = None
            if record is not None:
                path = root / "gate.json"
                path.write_text(json.dumps(record), encoding="utf-8")
            try:
                public.check_gate(path, root)
                assert not refused, record
            except SystemExit:
                assert refused, record


def _checkout(folder):
    root = Path(folder) / "repo"
    (root / "engine" / "data").mkdir(parents=True)
    (root / "engine" / "rule.py").write_text("RULE = 1\n", encoding="utf-8")
    (root / "engine" / "data" / "weights_manifest.json").write_text(json.dumps({"files": {"words.json": "pinned"}}), encoding="utf-8")
    (root / ".gitignore").write_text("engine/data/words.json\n", encoding="utf-8")
    (root / "engine" / "data" / "words.json").write_text("[1]", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base")
    return root


def test_the_hash_covers_the_data_files_the_engine_loads():
    # 2026-12-06: main's engine/data held word vectors the manifest does not pin; the code's hash could not tell
    import os
    with tempfile.TemporaryDirectory() as folder:
        root = _checkout(folder)
        held_env = os.environ.pop("PREREASONER_DATA_DIR", None)
        try:
            before = public.engine_hash(root)
            (root / "engine" / "data" / "words.json").write_text("[2]", encoding="utf-8")
            assert public.engine_hash(root) != before
            other = Path(folder) / "release"
            other.mkdir()
            (other / "words.json").write_text("[1]", encoding="utf-8")
            os.environ["PREREASONER_DATA_DIR"] = str(other)
            assert public.engine_hash(root) == before     # the folder the engine loads from is the one hashed
        finally:
            os.environ.pop("PREREASONER_DATA_DIR", None)
            if held_env is not None:
                os.environ["PREREASONER_DATA_DIR"] = held_env


def test_a_run_is_stamped_as_it_begins_and_refused_if_the_engine_changes():
    import os
    with tempfile.TemporaryDirectory() as folder:
        root = _checkout(folder)
        held_env = os.environ.pop("PREREASONER_DATA_DIR", None)
        try:
            run = Path(folder) / "run"
            stamp = public.stamp_run(run, root)
            assert public.run_stamp(run) == stamp["engine_hash"] == public.engine_hash(root)
            public.confirm_stamp(run, root)
            (root / "engine" / "rule.py").write_text("RULE = 2\n", encoding="utf-8")
            for step in (lambda: public.confirm_stamp(run, root), lambda: public.stamp_run(run, root)):
                try:
                    step()
                    raise AssertionError("a run measured on two engines was accepted")
                except SystemExit:
                    pass
        finally:
            if held_env is not None:
                os.environ["PREREASONER_DATA_DIR"] = held_env


def test_a_model_alone_reads_each_question_on_its_own_payload():
    """The models' columns (run_frontier, run_reader) read what the engine reads: a question of our own sets on its own
    payload (under the sidebar's, its own tab in view first), not its workbook's first question's (the 2026-12-08
    review: 17 of fresh dev's 622 questions are on a tab the first question's eight tabs do not hold). A public set's
    questions share their one table, read once; a refused workbook refuses each of its questions."""
    from types import SimpleNamespace

    reads = []

    def read(item):
        reads.append(item.id)
        if item.book == "refused":
            raise ValueError("over the limit")
        return [{"name": f"tab of {item.id}"}]

    own = [SimpleNamespace(id=f"fd/FD-{n}", book="w") for n in (1, 2)]
    got = list(public.item_payloads(own, read))
    assert [tables[0]["name"] for _, tables, _ in got] == ["tab of fd/FD-1", "tab of fd/FD-2"] and reads == ["fd/FD-1", "fd/FD-2"]
    reads.clear()
    shared = [SimpleNamespace(id=f"nu-{n}", book="csv/1.csv") for n in (1, 2)]
    got = list(public.item_payloads(shared, read))
    assert reads == ["nu-1"] and got[0][1] is got[1][1], "a public set's table is read once"
    refused = list(public.item_payloads([SimpleNamespace(id="nu-3", book="refused"), SimpleNamespace(id="nu-4", book="refused")], read))
    assert all(tables is None and isinstance(error, ValueError) for _, tables, error in refused)


def test_a_teacher_answers_each_closed_question_with_its_option_and_is_replayed():
    """The taught run (--system taught): each closed question the engine builds is answered by the teacher's option at
    TAUGHT_P and its other options share the rest, so decide() reads exactly its options; the answer is kept by the
    body, the gold program and the prompt, so a rerun replays it and another program or prompt asks again; a question
    with no gold program is refused before any call."""
    import engine.llm as llm
    from types import SimpleNamespace
    sent = []

    def teacher(body, item):
        sent.append(item.id)
        return {"answers": {"form": "o01", "measure": "none"}, "lacking": "offered", "note": "no option names Total",
                "usage": {"promptTokenCount": 10, "candidatesTokenCount": 2}}

    questions = {"form": {"instructions": "what kind", "criteria": {"o00": "agg", "o01": "rank"}},
                 "measure": {"instructions": "which column", "criteria": {"none": "none", "o00": "Total", "o01": "Year"}}}
    held_send, held_work, held_public = public.taught_send, public.WORK, public.PUBLIC
    with tempfile.TemporaryDirectory() as folder:
        public.taught_send, public.WORK, public.PUBLIC = teacher, Path(folder) / "work", Path(folder) / "public"
        try:
            ledger = public.Ledger("run", 5.0)
            item = SimpleNamespace(id="fd/FD-1", question="which year had the highest total?", program="df.max()", answer="2021")
            transport = public.Taught(ledger, "batch")
            transport.begin(item)
            answer = transport(llm.decisions_payload({"q": 1}, questions))
            probabilities = {name: field["probabilities"] for name, field in answer["answers"].items()}
            assert probabilities["form"] == {"o00": 1.0 - public.TAUGHT_P, "o01": public.TAUGHT_P}
            assert abs(probabilities["measure"]["none"] - public.TAUGHT_P) < 1e-9 and abs(sum(probabilities["measure"].values()) - 1.0) < 1e-9
            assert transport.notes() == [{"questions": ["form", "measure"], "lacking": "offered", "note": "no option names Total"}]
            again = public.Taught(ledger, "batch2")
            again.begin(item)
            again(llm.decisions_payload({"q": 1}, questions))
            assert sent == ["fd/FD-1"], "a recorded teacher's answer was asked again"
            other = SimpleNamespace(**{**vars(item), "program": "df.min()"})
            again.begin(other)
            again(llm.decisions_payload({"q": 1}, questions))
            assert sent == ["fd/FD-1", "fd/FD-1"], "another program replayed the first program's answer"
            try:
                again.begin(SimpleNamespace(**{**vars(item), "program": ""}))
                raise AssertionError("a question with no gold program was taught")
            except ValueError:
                pass
        finally:
            public.taught_send, public.WORK, public.PUBLIC = held_send, held_work, held_public


def test_the_own_sets_stage_map_takes_each_miss_at_its_first_losing_stage():
    """taught_stages: a right answer, warned or not, is right; a listed right answer not shown is the choice; an unbuilt
    question the taught reading builds is the reading; one it does not build is staged by what the teacher says the
    reading call's options lack (sheet, shortlist, builder, decoder), never by another call's say; a question with no
    taught record is unmeasured."""
    reference = {
        "fd/A": {"label": "right", "listed_right": [True], "level": "likely_wrong"},
        "fd/B": {"label": "wrong", "listed_right": [False, True]},
        "fd/C": {"label": "asked", "listed_right": [False]},
        "fd/D": {"label": "flagged_wrong", "listed_right": [False]},
        "fd/E": {"label": "wrong", "listed_right": []},
        "fd/F": {"label": "asked", "listed_right": [False]},
    }
    reading = lambda lacking: {"questions": ["aggregate", "form", "measure"], "lacking": lacking, "note": lacking}
    taught = {
        "fd/C": {"engine": True, "listed_right": [True], "taught": [reading("nothing")]},
        "fd/D": {"engine": False, "listed_right": [False], "taught": [{"questions": ["c000"], "lacking": "sheet", "note": ""}, reading("offered")]},
        "fd/E": {"engine": False, "listed_right": [False], "taught": [reading("nothing")]},
    }
    import regress.run_dev_decisions as dev
    held_reference, held_records, held_work = dev.reference, public.records, public.WORK
    with tempfile.TemporaryDirectory() as folder:
        dev.reference, public.WORK = (lambda name: reference), Path(folder)
        public.records = lambda run, name, system: taught
        try:
            counts = public.taught_stages("freshdev", "taught-run")
            staged = {row["id"]: row["stage"] for row in map(json.loads, (Path(folder) / "taught-run" / "freshdev" / "stages.jsonl").read_text(encoding="utf-8").splitlines())}
        finally:
            dev.reference, public.records, public.WORK = held_reference, held_records, held_work
    assert staged == {"fd/A": "right", "fd/B": "choice", "fd/C": "reading", "fd/D": "shortlist", "fd/E": "decoder", "fd/F": "unmeasured"}, staged
    assert counts["right"] == 1 and counts["unmeasured"] == 1 and sum(counts.values()) == 6


TESTS = [test_a_change_that_wins_no_more_than_it_loses_elsewhere_is_not_kept, test_more_unmarked_wrong_answers_are_not_kept_even_with_more_wins, test_unmarked_wrong_answers_are_weighed_as_a_share_of_the_answered, test_an_error_is_no_answer_the_rate_can_weigh,
         test_a_level_change_is_kept_without_claiming_a_gain, test_an_accuracy_gain_needs_the_sign_test, test_a_set_not_read_whole_keeps_nothing,
         test_the_judge_half_is_counted_from_two_reads, test_a_judge_read_holding_a_served_error_is_not_judged,
         test_keeping_changed_engine_files_needs_their_gate_record, test_churn_is_not_kept,
         test_what_production_serves_is_reported, test_the_hash_covers_the_data_files_the_engine_loads,
         test_a_run_is_stamped_as_it_begins_and_refused_if_the_engine_changes, test_a_model_alone_reads_each_question_on_its_own_payload,
         test_a_teacher_answers_each_closed_question_with_its_option_and_is_replayed, test_the_own_sets_stage_map_takes_each_miss_at_its_first_losing_stage]




def main():
    failed = 0
    for test in TESTS:
        try:
            test()
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {test.__name__}: {exc}")
    print(f"keep gate: {len(TESTS) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
