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


TESTS = [test_a_change_that_wins_no_more_than_it_loses_elsewhere_is_not_kept, test_more_unmarked_wrong_answers_are_not_kept_even_with_more_wins,
         test_a_level_change_is_kept_without_claiming_a_gain, test_an_accuracy_gain_needs_the_sign_test, test_a_set_not_read_whole_keeps_nothing,
         test_the_judge_half_is_counted_from_two_reads, test_keeping_changed_engine_files_needs_their_gate_record]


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
