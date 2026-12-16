"""The model-id check (regress/decision_model_check.py) calls a new id equal to the old only on a whole comparison: a
pinned, non-empty sample of distinct recorded bodies, and answers holding exactly each body's questions and options
(an absent option is not 0), finite probabilities from 0 to 1 and the same choices, equal to the record and to
themselves asked again. The old id's controls are reported apart and never decide. Fake transport and store: no
network. Before 2026-12-15's review an empty sample, a sample of one body twice and an answer missing or adding a
zero-probability option all passed."""
from __future__ import annotations

import contextlib
import copy
import gzip
import hashlib
import io
import json
import sys
import tempfile
from pathlib import Path

from engine import llm
from regress import decision_model_check as check
from regress import eval_sets

OLD, NEW = "model-old", "model-new"


def _body(index: int) -> bytes:
    questions = {"aggregate": {"criteria": {"none": "none of these", "o00": "sum", "o01": "count"},
                               "instructions": "Which aggregate?", "type": "choice"},
                 "column": {"criteria": {"none": "none of these", "o00": f"price {index}"},
                            "instructions": "Which column?", "type": "choice"}}
    return json.dumps({"input": {"question": f"question {index}"}, "model": OLD, "questions": questions},
                      ensure_ascii=False, sort_keys=True).encode("utf-8")


def _answer(index: int) -> dict:
    return {"answers": {"aggregate": {"choice": "o00", "confidence": 0.7, "type": "choice",
                                      "probabilities": {"none": 0.2, "o00": 0.7, "o01": 0.1}},
                        "column": {"choice": "o00", "confidence": 1.0, "type": "choice",
                                   "probabilities": {"none": 0.0, "o00": 1.0}}},
            "tokens": 100 + index}


class _Store:
    def __init__(self, held: dict):
        self.held = held

    def get(self, key):
        return self.held.get(key)


def _run(lines: list[bytes], answer_for, recorded: dict | None = None, pins: tuple | None = None):
    """The check's exit and record on ``lines``; ``answer_for(model, index, attempt)`` answers each call."""
    raw = b"".join(line + b"\n" for line in lines)
    if recorded is None:
        recorded = {llm.decision_hash(line): _answer(i) for i, line in enumerate(lines)}
    calls, seen = [], {}

    def transport(payload: bytes) -> dict:
        body = json.loads(payload)
        model = body["model"]
        body["model"] = OLD
        index = lines.index(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        seen[(model, index)] = seen.get((model, index), 0) + 1
        calls.append((model, index))
        return answer_for(model, index, seen[(model, index)])

    with tempfile.TemporaryDirectory() as folder:
        sample, out = Path(folder) / "bodies.jsonl.gz", Path(folder) / "out.json"
        with gzip.GzipFile(sample, "wb", mtime=0) as target:
            target.write(raw)
        sha, count, questions = pins or (hashlib.sha256(raw).hexdigest(), len(lines), 2 * len(lines))
        saved = (llm.DECISIONS_TRANSPORT, eval_sets.CallStore)
        llm.DECISIONS_TRANSPORT = transport
        eval_sets.CallStore = lambda _path: _Store(recorded)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                status = check.main([OLD, NEW, str(sample), str(out), "--sha256", sha, "--bodies", str(count),
                                     "--questions", str(questions), "--threads", "1"])
        finally:
            llm.DECISIONS_TRANSPORT, eval_sets.CallStore = saved
        record = json.loads(out.read_text(encoding="utf-8")) if out.exists() else None
    return status, record, calls


def _same(model, index, attempt):
    return _answer(index)


def _new_changed(change):
    """The new id's answers changed by ``change``; the old id's as recorded."""
    def answer(model, index, attempt):
        a = _answer(index)
        if model == NEW:
            change(a)
        return a
    return answer


LINES = [_body(i) for i in range(3)]


def test_a_whole_identical_comparison_passes_and_reports_its_sample():
    status, record, calls = _run(LINES, _same)
    assert status == 0, record["summary"]
    summary = record["summary"]
    assert summary["gate"] is True
    assert summary["sample"]["bodies"] == 3 and summary["sample"]["distinct"] == 3 and summary["sample"]["questions"] == 6
    assert summary["new_vs_recorded"]["identical"] == 3 and summary["new_again_vs_new"]["identical"] == 3
    assert len(calls) == 12      # old, new, old again, new again for each body


def test_an_empty_or_repeated_or_unpinned_sample_is_refused_before_any_call():
    empty = _run([], _same, pins=(hashlib.sha256(b"").hexdigest(), 0, 0))
    assert empty[0] == 2 and empty[2] == [], empty[:1]
    twice = [LINES[0], LINES[0]]
    repeated = _run(twice, _same)
    assert repeated[0] == 2 and repeated[2] == []
    raw = b"".join(line + b"\n" for line in LINES)
    for pins in (("0" * 64, 3, 6), (hashlib.sha256(raw).hexdigest(), 4, 6), (hashlib.sha256(raw).hexdigest(), 3, 7)):
        refused = _run(LINES, _same, pins=pins)
        assert refused[0] == 2 and refused[2] == [], pins


def test_a_malformed_or_unrecorded_sample_is_refused_before_any_call():
    no_options = json.dumps({"input": {}, "model": OLD, "questions": {"q": {"criteria": {}}}}).encode("utf-8")
    assert _run([LINES[0], no_options], _same)[0] == 2
    assert _run([LINES[0], b"not json"], _same)[0] == 2
    unrecorded = {llm.decision_hash(LINES[0]): _answer(0)}
    status, _record, calls = _run(LINES[:2], _same, recorded=unrecorded)
    assert status == 2 and calls == []
    broken = {llm.decision_hash(line): _answer(i) for i, line in enumerate(LINES)}
    del broken[llm.decision_hash(LINES[1])]["answers"]["column"]["probabilities"]["none"]
    assert _run(LINES, _same, recorded=broken)[0] == 2


def _without_zero_option(a):
    del a["answers"]["column"]["probabilities"]["none"]


def _with_extra_zero_option(a):
    a["answers"]["column"]["probabilities"]["o99"] = 0.0


def _with_extra_question(a):
    a["answers"]["extra"] = copy.deepcopy(a["answers"]["column"])


def _without_question(a):
    del a["answers"]["aggregate"]


def _nan(a):
    a["answers"]["aggregate"]["probabilities"]["o01"] = float("nan")


def _over_one(a):
    a["answers"]["aggregate"]["probabilities"]["o01"] = 1.7


def _boolean(a):
    a["answers"]["column"]["probabilities"]["o00"] = True


def _choice_not_an_option(a):
    a["answers"]["aggregate"]["choice"] = "o07"


def _other_choice(a):
    a["answers"]["aggregate"]["choice"] = "none"


def _other_probability(a):
    a["answers"]["aggregate"]["probabilities"].update({"o00": 0.69, "o01": 0.11})


def test_an_answer_not_whole_or_not_equal_fails_the_gate_without_zero_fill():
    for change in (_without_zero_option, _with_extra_zero_option, _with_extra_question, _without_question, _nan, _over_one,
                   _boolean, _choice_not_an_option, _other_choice, _other_probability):
        status, record, _calls = _run(LINES, _new_changed(change))
        assert status == 1, change.__name__
        assert record["summary"]["gate"] is False and record["summary"]["new_vs_recorded"]["identical"] == 0, change.__name__


def test_a_new_id_that_answers_otherwise_when_asked_again_fails_the_gate():
    def answer(model, index, attempt):
        a = _answer(index)
        if model == NEW and attempt == 2:
            _other_probability(a)
        return a
    status, record, _calls = _run(LINES, answer)
    assert status == 1
    assert record["summary"]["new_vs_recorded"]["identical"] == 3
    assert record["summary"]["new_again_vs_new"]["identical"] == 0


def test_the_old_ids_controls_are_reported_apart_and_do_not_decide():
    def retired(model, index, attempt):
        if model == OLD:
            raise llm.LLMUnavailable("Decisions API answered 404")
        return _answer(index)
    status, record, _calls = _run(LINES, retired)
    assert status == 0
    controls = record["summary"]["controls"]
    assert controls["old_vs_recorded"]["unanswered"] == 3 and controls["old_again_vs_old"]["unanswered"] == 3
    assert all("404" in row["unanswered"]["old"][0] for row in record["rows"])


TESTS = [
    test_a_whole_identical_comparison_passes_and_reports_its_sample,
    test_an_empty_or_repeated_or_unpinned_sample_is_refused_before_any_call,
    test_a_malformed_or_unrecorded_sample_is_refused_before_any_call,
    test_an_answer_not_whole_or_not_equal_fails_the_gate_without_zero_fill,
    test_a_new_id_that_answers_otherwise_when_asked_again_fails_the_gate,
    test_the_old_ids_controls_are_reported_apart_and_do_not_decide,
]

if __name__ == "__main__":
    failed = 0
    for test in TESTS:
        try:
            test()
            print(f"  ok    {test.__name__}")
        except Exception as exc:                                     # noqa: BLE001
            failed += 1
            print(f"  FAIL  {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"test_decision_model_check: {len(TESTS) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
