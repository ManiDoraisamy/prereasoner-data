"""The keep rule's own contract (regress/run_public.py gate, check_gate): a change to the engine is kept only on questions
never read, it is an accuracy gain only at a passed sign test, and the dev replay refuses to keep engine files no gate
record kept. Hermetic: a temporary git checkout stands for the repository."""
import json
import subprocess
import tempfile
from pathlib import Path

import regress.run_public as public


def held(wins, losses, before, after, questions=100, expected=100):
    return {"questions": questions, "expected": expected, "wins": wins, "losses": losses, "unmarked wrong": [before, after]}


def test_a_change_that_wins_no_more_than_it_loses_elsewhere_is_not_kept():
    # 2026-12-05: four rules written from one fresh dev question each won 6 and lost 9 on the other sets
    verdict = public.gate_verdict({"a": held(6, 9, 40, 40), "b": held(0, 0, 10, 10)})
    assert verdict["verdict"] == "not kept", verdict


def test_more_unmarked_wrong_answers_are_not_kept_even_with_more_wins():
    verdict = public.gate_verdict({"a": held(5, 1, 40, 41)})
    assert verdict["verdict"] == "not kept", verdict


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
    assert counts["unmarked wrong"] == [1, 0] and counts["served right"] == [2, 3], counts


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


def test_a_frozen_read_counts_its_errors_by_kind_without_the_sheets_words():
    """The never-read read of 2026-12-09 counted 80 errors on both trees and kept no kind for any (each row's kind was
    dropped before it was written), so what the person was refused could not be told without reading the walled set.
    A read now keeps each error's type and the limit a refused upload names, never the text naming the sheet, counts
    them in its totals, and asks an erred question again when resumed."""
    import regress.run_frozen as frozen

    class UploadRefused(Exception):
        pass

    refused = frozen.error_class(UploadRefused('Sheet "Payroll Smith": each worksheet may contain at most 256 columns'))
    assert refused == "UploadRefused: at most 256 columns", refused
    assert frozen.error_class(UploadRefused('Sheet "Payroll Smith": an expanded worksheet is too large')) == "UploadRefused: an expanded worksheet is too large"
    assert frozen.error_class(UploadRefused("This workbook has more than 8 data regions. Choose the sheets")) == "UploadRefused: more than 8 data regions"
    assert frozen.error_class(UploadRefused('Sheet "cases too large": an expanded worksheet is too large')) == "UploadRefused: an expanded worksheet is too large"
    sidebar = UploadRefused("Not read: “too large payroll” (it has more than 256 columns), “Notes” (it has more than 50,000 data rows).")
    assert frozen.error_class(sidebar) == "UploadRefused: more than 256 columns"
    assert frozen.error_class(KeyError("Smith")) == "KeyError"
    rows = [{"id": "a", "first": "answer", "first_right": True, "final": "answer", "final_right": True, "why": None},
            {"id": "b", "first": "error", "first_right": False, "final": "error", "final_right": False, "why": refused},
            {"id": "c", "first": "error", "first_right": False, "final": "answer", "final_right": True, "why": "no rows"}]
    assert frozen.totals(rows)["why"] == {"UploadRefused: at most 256 columns": 1, "no rows": 1}
    assert [row["id"] for row in frozen.asked_again(rows)] == ["a"]


TESTS = [test_a_change_that_wins_no_more_than_it_loses_elsewhere_is_not_kept, test_more_unmarked_wrong_answers_are_not_kept_even_with_more_wins,
         test_a_level_change_is_kept_without_claiming_a_gain, test_an_accuracy_gain_needs_the_sign_test, test_a_set_not_read_whole_keeps_nothing,
         test_the_judge_half_is_counted_from_two_reads, test_keeping_changed_engine_files_needs_their_gate_record, test_churn_is_not_kept,
         test_what_production_serves_is_reported, test_the_hash_covers_the_data_files_the_engine_loads,
         test_a_run_is_stamped_as_it_begins_and_refused_if_the_engine_changes, test_a_model_alone_reads_each_question_on_its_own_payload,
         test_a_frozen_read_counts_its_errors_by_kind_without_the_sheets_words]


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
