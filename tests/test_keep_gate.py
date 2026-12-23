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
        counts = public.judge_counts(base, candidate, {"q1", "q2", "q3"})
    assert counts["right"] == [2, 2] and counts["wins"] == 1 and counts["losses"] == 1, counts
    assert counts["unmarked wrong"] == [1, 0] and counts["served right"] == [2, 3] and counts["answered"] == [3, 3], counts


def test_a_judge_read_holding_a_served_error_is_not_judged():
    """A question the engine never answered is the run's (a refused database connection), not the engine's: counted as
    a loss it decided the tie order's verdict (2026-12-13), so a read holding one is asked again before it is judged,
    whatever its why says (a request that raised wrote its error's class there, and was judged)."""
    with tempfile.TemporaryDirectory() as folder:
        base, candidate = Path(folder) / "a.jsonl", Path(folder) / "b.jsonl"
        base.write_text(json.dumps({"id": "q1", "first": "answer", "first_right": True, "final_right": True, "level": "likely_correct"}) + "\n", encoding="utf-8")
        candidate.write_text(json.dumps({"id": "q1", "first": "error", "first_right": False, "final_right": False, "level": None, "why": "served error"}) + "\n", encoding="utf-8")
        for why in ("served error", "OperationalError"):
            candidate.write_text(json.dumps({"id": "q1", "first": "error", "first_right": False, "final_right": False, "level": None, "why": why}) + "\n", encoding="utf-8")
            try:
                public.judge_counts(base, candidate, {"q1"})
            except SystemExit as refused:
                assert "never answered" in str(refused) and "--resume" in str(refused), refused
            else:
                raise AssertionError(f"a read with an unanswered question ({why}) was judged")
        candidate.write_text(json.dumps({"id": "q1", "first": "error", "first_right": False, "final_right": False, "level": "very_likely_wrong", "why": "no rows"}) + "\n", encoding="utf-8")
        assert public.judge_counts(base, candidate, {"q1"})["losses"] == 1     # an answer of no rows is the engine's own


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
        base = public.engine_hash(root)
        assert public.check_gate(None, root, base) == base     # a reference kept on these very files: nothing to judge
        try:     # never kept on them: committed is no exemption
            public.check_gate(None, root)
            raise AssertionError("an engine no reference was kept on passed without a gate record")
        except SystemExit:
            pass
        (root / "engine" / "rule.py").write_text("RULE = 2\n", encoding="utf-8")
        sets = {name: held(0, 0, 3, 3) for name in (*public.GATE, "judge half")}
        lost = {**sets, "judge half": held(0, 2, 3, 3)}
        for record, refused in ((None, True), ({"engine_hash": "other", "verdict": "an accuracy gain", "sets": sets}, True),
                                ({"engine_hash": public.engine_hash(root), "verdict": "not kept", "sets": sets}, True),
                                # the owner's word keeps what the rule does not (2026-12-23); any other word does not, and its counts must still give its verdict
                                ({"engine_hash": public.engine_hash(root), "verdict": "not kept", "sets": lost, "kept by": "the owner's word, 2026-12-23: Ship the batch"}, False),
                                ({"engine_hash": public.engine_hash(root), "verdict": "not kept", "sets": lost, "kept by": "the session's own judgment"}, True),
                                ({"engine_hash": public.engine_hash(root), "verdict": "not kept", "sets": sets, "kept by": "the owner's word, 2026-12-23: Ship the batch"}, True),
                                ({"engine_hash": public.engine_hash(root), "verdict": "kept, no accuracy gain claimed"}, True),     # no counts
                                ({"engine_hash": public.engine_hash(root), "verdict": "kept, no accuracy gain claimed", "sets": lost}, True),     # its counts lose
                                ({"engine_hash": public.engine_hash(root), "verdict": "kept, no accuracy gain claimed", "sets": sets}, False)):
            path = None
            if record is not None:
                path = root / "gate.json"
                path.write_text(json.dumps(record), encoding="utf-8")
            try:
                public.check_gate(path, root, base)
                assert not refused, record
            except SystemExit:
                assert refused, record


def test_a_committed_change_is_gated_as_an_uncommitted_one_is():
    """The third outside review (2026-12-15): check_gate returned at once when the engine's files equal HEAD's, so a
    change committed before its keep needed no gate record. A reference is kept on an engine hash: a committed change
    is refused without the record measured on its files, and kept with it."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "engine").mkdir()
        (root / "engine" / "rule.py").write_text("RULE = 1\n", encoding="utf-8")
        _git(root, "init", "-q")
        _git(root, "add", ".")
        _git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base")
        base = public.engine_hash(root)
        (root / "engine" / "rule.py").write_text("RULE = 2\n", encoding="utf-8")
        _git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-am", "change")
        try:
            public.check_gate(None, root, base)
            raise AssertionError("a committed change was kept without its gate record")
        except SystemExit:
            pass
        sets = {name: held(0, 0, 3, 3) for name in (*public.GATE, "judge half")}
        path = root / "gate.json"
        path.write_text(json.dumps({"engine_hash": public.engine_hash(root), "verdict": "kept, no accuracy gain claimed", "sets": sets}), encoding="utf-8")
        assert public.check_gate(path, root, base) == public.engine_hash(root)


def test_a_kept_reference_names_the_engine_and_gate_it_was_kept_on():
    """regress/run_dev_decisions.py keep_reference writes, beside the set, the engine hash and the gate record that kept
    it (kept.json), which the next keep reads."""
    from regress import run_dev_decisions as dev

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        dev.keep_reference("messy", [{"id": "a", "label": "right"}], folder=root, on=("abc", root / "gate.json"))
        assert dev.kept_on("messy", root) == "abc" and dev.kept_on("freshdev", root) is None
        held = json.loads((root / dev.KEPT_ON).read_text(encoding="utf-8"))
        assert held["messy"]["gate"].endswith("gate.json"), held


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

def test_the_gate_stamp_tracks_the_runtime_copy_of_a_committed_head():
    # 2026-12-11 review: with PREREASONER_DATA_DIR elsewhere the engine loads a committed head (mark.json, ...) from that
    # folder, but the stamp hashed only the checkout's copy, so a run whose head changed under it kept its stamp
    import os
    import shutil
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as folder:
        root = _checkout(folder)
        packaged = root / "engine" / "data"
        head = packaged / "key_head.json"
        head.write_text('{"threshold": 0.95}', encoding="utf-8")
        manifest_path = packaged / "weights_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["committed_artifacts"] = {head.name: {"sha256": "pinned"}}
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        _git(root, "add", "engine/data")
        runtime = shutil.copytree(packaged, Path(folder) / "runtime")
        run = Path(folder) / "run"
        with patch.object(os, "environ", {**os.environ, "PREREASONER_DATA_DIR": str(packaged)}):
            public.stamp_run(run, root)
            os.environ["PREREASONER_DATA_DIR"] = str(runtime)
            public.confirm_stamp(run, root)     # a byte-identical copy keeps the stamp
            for content in ('{"threshold": 0.70}', None):
                if content is None:
                    (runtime / head.name).unlink()
                else:
                    (runtime / head.name).write_text(content, encoding="utf-8")
                try:
                    public.confirm_stamp(run, root)
                except SystemExit:
                    continue
                raise AssertionError("a changed or missing runtime head kept the run's stamp")


def test_a_resumed_frozen_read_reads_a_refused_workbook_again():
    # 2026-12-11 review: --resume kept a refused row (a workbook the archive had not yet fetched), so the read counted it
    # wrong for good although no model had seen it
    from types import SimpleNamespace
    from unittest.mock import patch

    import regress.run_frozen as frozen

    args = SimpleNamespace(system="neon", tag="sample", resume=True, cap=0, threads=1)
    items = [SimpleNamespace(id=f"fn/{key}", form="lookup", family="other") for key in ("answered", "refused")]
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        progress = root / "regress" / "results" / "frozen" / args.tag / "progress-neon.jsonl"
        progress.parent.mkdir(parents=True)
        previous = [{"id": items[0].id, "outcome": "wrong", "right": False},
                    {"id": items[1].id, "outcome": "refused", "right": False, "error": "FileNotFoundError: workbook"}]
        progress.write_text("".join(json.dumps(row) + "\n" for row in previous), encoding="utf-8")

        def read(system, batch, sink, done, *rest):
            assert done == {items[0].id}, done
            sink.write(json.dumps({"id": items[1].id, "outcome": "right", "right": True}) + "\n")

        with patch.object(frozen.dev, "ROOT", root), patch.object(frozen, "READS", root / "reads"), \
                patch.object(public, "WORK", root / "public"), patch.object(public, "run_frontier", read):
            frozen.alone(args, "freshunread", "fresh_unread", items, "sample", False)
        assert [row["outcome"] for row in map(json.loads, progress.read_text(encoding="utf-8").splitlines())] == ["wrong", "right"]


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

    for prefix in public.eval_sets.FRESH_ROOTS:     # every fresh set, the never-read one (fn/) included, as the sidebar sends it
        own = [SimpleNamespace(id=f"{prefix}/q{n}", book="w") for n in (1, 2)]
        assert all(public.own_upload(item) == "sidebar" for item in own), prefix
        got = list(public.item_payloads(own, read))
        assert [tables[0]["name"] for _, tables, _ in got] == [f"tab of {item.id}" for item in own]
        assert reads == [item.id for item in own]
        reads.clear()
    assert public.own_upload(SimpleNamespace(id="messy1/q1")) == "grids"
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


def test_a_record_file_that_differs_from_its_manifest_is_never_judged():
    """The gate read records without checking them against the set (the 2026-12-15 review: 6 of 8 fixtures kept that
    should not be): the reader kept a question's last row, so an error row before it vanished; compare intersected the
    sides, so an id outside the set, a substitute for one, or an error on an id the other side lacks was never counted;
    an unknown kind counted as answered; a side answering nothing was kept at 0 of 0. Each way a record file can differ
    from its manifest is refused, on every gate set and on the judge half; the well-formed control is judged."""
    import contextlib
    import io
    from types import SimpleNamespace
    from unittest.mock import patch

    manifest = [SimpleNamespace(id=str(at)) for at in range(10)]

    def engine_rows(case, side, first):
        rows = [{"id": str(at), "kind": "answered", "engine": at != 9, "level": "likely_correct"} for at in range(10)]
        if not first or side == "base" and case not in ("missing", "substitute"):
            return rows
        if case == "repeated":
            rows.insert(0, {**rows[-1], "kind": "error", "engine": False})
        elif case == "repeated, same row":
            rows.append(dict(rows[0]))
        elif case == "outside":
            rows.append({"id": "extra", "kind": "error", "engine": False})
        elif case == "missing":
            rows.pop()
        elif case == "substitute":
            rows[-1]["id"] = "substitute"
        elif case == "unknown kind":
            rows[-1]["kind"] = "bogus"
        elif case == "no kind":
            rows[-1].pop("kind")
        elif case == "ungraded":
            rows[-1].pop("engine")
        elif case == "graded as text":
            rows[-1]["engine"] = "false"
        elif case == "no id":
            rows[-1].pop("id")
        elif case == "error":
            rows[-1].update(kind="error", engine=False)
        return rows

    def judge_rows(case, side):
        row = {"id": "j", "first": "answer", "final": "answer", "first_right": True, "final_right": True, "level": "likely_correct"}
        if side == "base":
            return [row]
        return {"judge repeated": [{**row, "first": "error", "first_right": False, "level": None, "why": "served error"}, row],
                "judge outside": [row, {**row, "id": "k"}], "judge missing": [],
                "judge unanswered": [{**row, "first": "error", "first_right": False, "level": None, "why": "KeyError"}],
                "judge unknown outcome": [{**row, "first": "answered"}],
                "judge ungraded": [{key: value for key, value in row.items() if key != "first_right"}]}.get(case, [row])

    cases = ("control", "repeated", "repeated, same row", "outside", "missing", "substitute", "unknown kind", "no kind", "ungraded",
             "graded as text", "no id", "error", "judge repeated", "judge outside", "judge missing", "judge unanswered",
             "judge unknown outcome", "judge ungraded")
    for case in cases:
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            root = Path(folder)
            stack.enter_context(patch.object(public, "WORK", root))
            stack.enter_context(patch.object(public, "GATES", root / "gates"))
            stack.enter_context(patch.object(public, "items_of", lambda name, limit, rows: (manifest, None)))
            stack.enter_context(patch.object(public.eval_sets, "fresh_judge", lambda: [SimpleNamespace(id="j")]))
            stack.enter_context(patch.object(public, "engine_hash", lambda root=None: "fixture"))
            judges = []
            for side in ("base", "candidate"):
                for at, name in enumerate(public.GATE):
                    (root / side / name).mkdir(parents=True)
                    (root / side / name / "engine.jsonl").write_text(
                        "".join(json.dumps(row) + "\n" for row in engine_rows(case, side, at == 0)), encoding="utf-8")
                (root / side / "judge").mkdir()
                path = root / side / "judge" / "progress.jsonl"
                path.write_text("".join(json.dumps(row) + "\n" for row in judge_rows(case, side)), encoding="utf-8")
                judges.append(str(path))
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    record = public.gate("base", "candidate", tuple(judges))
            except SystemExit as refused:
                assert case != "control", refused
                continue
            assert case == "control", f"{case}: judged {record['verdict']}"
            assert record["verdict"] == "kept, no accuracy gain claimed" and record["answered"] == [31, 31], record
    # counts no gate can weigh
    good = held(0, 0, 1, 1, questions=10, expected=10)
    for broken in ({**good, "answered": [10, 0], "unmarked wrong": [1, 0]}, {**good, "answered": [0, 0], "unmarked wrong": [0, 0]},
                   {**good, "expected": 0, "questions": 0}, {**good, "questions": 11}, {**good, "wins": True},
                   {**good, "losses": -1}, {**good, "answered": [10, "10"]}, {**good, "unmarked wrong": [1, 11]},
                   {**good, "answered": [10]}, {**good, "errors": [0, 1.0]}, {**good, "wins": 6, "losses": 5}):
        try:
            public.gate_verdict({"a": broken})
        except SystemExit:
            continue
        raise AssertionError(f"judged {broken}")
    assert public.gate_verdict({"a": good})["verdict"] == "kept, no accuracy gain claimed"


def test_two_processes_of_one_pid_keep_their_own_spend():
    """2026-12-16: the cloud gate runs each set in its own container, where every process is pid 1, so the four sets
    wrote one spend file through one temporary file: a rename took another set's, 33 questions of two runs failed with
    FileNotFoundError, and each write replaced the other sets' spend, which the cap is checked on."""
    held_work, held_pid = public.WORK, public.os.getpid
    with tempfile.TemporaryDirectory() as folder:
        public.WORK, public.os.getpid = Path(folder), lambda: 1
        try:
            first, second = public.Ledger("run", 5.0), public.Ledger("run", 5.0)
            first.add("decisions", 1_000_000, 0)
            second.add("decisions", 2_000_000, 0)
            first.add("decisions", 1_000_000, 0)
        finally:
            public.WORK, public.os.getpid = held_work, held_pid
        spend = Path(folder) / "run" / "spend"
        assert len(list(spend.glob("*.json"))) == 2 and not list(spend.glob("*.tmp")), sorted(path.name for path in spend.iterdir())
        assert abs(first.total() - 0.40) < 1e-9 and abs(second.total() - 0.40) < 1e-9, (first.total(), second.total())


TESTS = [test_a_committed_change_is_gated_as_an_uncommitted_one_is, test_two_processes_of_one_pid_keep_their_own_spend,test_a_kept_reference_names_the_engine_and_gate_it_was_kept_on,
         test_a_change_that_wins_no_more_than_it_loses_elsewhere_is_not_kept, test_more_unmarked_wrong_answers_are_not_kept_even_with_more_wins, test_unmarked_wrong_answers_are_weighed_as_a_share_of_the_answered, test_an_error_is_no_answer_the_rate_can_weigh,
         test_a_level_change_is_kept_without_claiming_a_gain, test_an_accuracy_gain_needs_the_sign_test, test_a_set_not_read_whole_keeps_nothing,
         test_the_judge_half_is_counted_from_two_reads, test_a_judge_read_holding_a_served_error_is_not_judged,
         test_keeping_changed_engine_files_needs_their_gate_record, test_churn_is_not_kept,
         test_what_production_serves_is_reported, test_the_hash_covers_the_data_files_the_engine_loads,
         test_the_gate_stamp_tracks_the_runtime_copy_of_a_committed_head, test_a_resumed_frozen_read_reads_a_refused_workbook_again,
         test_a_run_is_stamped_as_it_begins_and_refused_if_the_engine_changes, test_a_model_alone_reads_each_question_on_its_own_payload,
         test_a_teacher_answers_each_closed_question_with_its_option_and_is_replayed,
         test_a_record_file_that_differs_from_its_manifest_is_never_judged]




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
