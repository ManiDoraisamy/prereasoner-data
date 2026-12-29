"""The keep rule's own contract (regress/run_public.py gate, check_gate): a change to the engine is kept only on questions
never read, it is an accuracy gain only at a passed sign test, and the dev replay refuses to keep engine files no gate
record kept. Hermetic: a temporary git checkout stands for the repository."""
import ast
import json
import re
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


class Gated:
    """A temporary checkout (an engine file, a grader, an importer file) with a gate's runs beside it: the GATE sets of
    ten questions each and a judge half of one, written by ``read`` as a run writes them, each stamped as it began."""

    def __init__(self, folder):
        import contextlib
        from types import SimpleNamespace
        from unittest.mock import patch

        self.root = Path(folder) / "repo"
        for name, text in (("engine/rule.py", "RULE = 1\n"), ("regress/eval_sets.py", "GRADER = 1\n"),
                           ("web/public/lib/workbook-import.js", "IMPORTER = 1\n"), ("regress/sets/sources.json", "{}\n")):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text, encoding="utf-8", newline="\n")
        _git(self.root, "init", "-q")
        _git(self.root, "add", ".")
        _git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base")
        self.work = Path(folder) / "work"
        self.stack = contextlib.ExitStack()
        manifest = [SimpleNamespace(id=str(at)) for at in range(10)]
        for target, name, value in ((public, "WORK", self.work), (public, "PUBLIC", Path(folder) / "public"), (public, "GATES", Path(folder) / "gates"),
                                    (public, "items_of", lambda name, limit, rows: (manifest, None)),
                                    (public.eval_sets, "fresh_judge", lambda: [SimpleNamespace(id="j")])):
            self.stack.enter_context(patch.object(target, name, value))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stack.close()

    def read(self, run, rows=None, judge=None, stamp=None):
        """A run's reads of every gate set and of the judge half; returns its judge read's progress file."""
        rows = rows or [{"id": str(at), "kind": "answered", "engine": at != 9, "level": "likely_correct"} for at in range(10)]
        judge = judge or [{"id": "j", "first": "answer", "final": "answer", "first_right": True, "final_right": True, "level": "likely_correct"}]
        stamp = stamp or public.stamp_now(self.root)
        for name in (*public.GATE, "judge"):
            folder = self.work / run / name
            folder.mkdir(parents=True, exist_ok=True)
            (folder / ("progress.jsonl" if name == "judge" else "engine.jsonl")).write_text(
                "".join(json.dumps(row) + "\n" for row in (judge if name == "judge" else rows)), encoding="utf-8")
            (folder / public.STAMP).write_text(json.dumps(stamp), encoding="utf-8")
        return str(self.work / run / "judge" / "progress.jsonl")

    def gate(self, base="base", candidate="candidate", owner=None):
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            record = public.gate(base, candidate, (str(self.work / base / "judge" / "progress.jsonl"), str(self.work / candidate / "judge" / "progress.jsonl")), owner)
        return record, public.GATES / f"{record['date']}-{candidate}.json"


def _refused(step) -> str | None:
    try:
        step()
    except SystemExit as refused:
        return str(refused)
    return None


def test_keeping_changed_engine_files_needs_their_gate_record():
    with tempfile.TemporaryDirectory() as folder, Gated(folder) as gated:
        root = gated.root
        kept = public.stamp_now(root)
        assert public.check_gate(None, root, kept) == kept     # a reference kept on these very files: nothing to judge
        assert _refused(lambda: public.check_gate(None, root)), "an engine no reference was kept on passed without a gate record"
        gated.read("base")
        (root / "engine" / "rule.py").write_text("RULE = 2\n", encoding="utf-8")
        assert _refused(lambda: public.check_gate(None, root, kept)), "changed engine files were kept without a gate record"
        lost = [{"id": "j", "first": "answer", "final": "answer", "first_right": False, "final_right": False, "level": "likely_wrong"}]
        gated.read("candidate")
        gated.read("loser", judge=lost)
        record, path = gated.gate()
        assert record["verdict"] == "kept, no accuracy gain claimed" and public.check_gate(path, root, kept) == public.stamp_now(root)
        record, path = gated.gate(candidate="loser")
        assert record["verdict"] == "not kept" and _refused(lambda: public.check_gate(path, root, kept)) == f"{path}: not kept"
        # the owner's word keeps what the rule does not (2026-12-23); any other word does not
        _record, path = gated.gate(candidate="loser", owner="Ship the batch")
        assert public.check_gate(path, root, kept) == public.stamp_now(root)
        held = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**held, "kept by": "the session's own judgment"}), encoding="utf-8")
        assert _refused(lambda: public.check_gate(path, root, kept)) == f"{path}: not kept"
        # a record of another engine, and one whose counts give another verdict than its word
        path.write_text(json.dumps({**held, "engine_hash": "other"}), encoding="utf-8")
        assert "engine" in _refused(lambda: public.check_gate(path, root, kept))
        path.write_text(json.dumps({**held, "verdict": "kept, no accuracy gain claimed"}), encoding="utf-8")
        assert "do not give its verdict" in _refused(lambda: public.check_gate(path, root, kept))
        path.write_text(json.dumps({key: value for key, value in held.items() if key != "sets"}), encoding="utf-8")
        assert "every gate set" in _refused(lambda: public.check_gate(path, root, kept))


def test_a_committed_change_is_gated_as_an_uncommitted_one_is():
    """The third outside review (2026-12-15): check_gate returned at once when the engine's files equal HEAD's, so a
    change committed before its keep needed no gate record. A reference is kept on what it was measured with: a
    committed change is refused without the record measured on its files, and kept with it."""
    with tempfile.TemporaryDirectory() as folder, Gated(folder) as gated:
        root = gated.root
        kept = public.stamp_now(root)
        gated.read("base")
        (root / "engine" / "rule.py").write_text("RULE = 2\n", encoding="utf-8")
        _git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-am", "change")
        assert _refused(lambda: public.check_gate(None, root, kept)), "a committed change was kept without its gate record"
        gated.read("candidate")
        _record, path = gated.gate()
        assert public.check_gate(path, root, kept)["engine_hash"] == public.engine_hash(root)


def test_a_kept_reference_names_what_it_was_kept_on_and_its_gate():
    """regress/run_dev_decisions.py keep_reference writes, beside the set, what it was kept on (the engine's hash, the
    measure and the settings: check_gate's return) and the gate record that kept it (kept.json), which the next keep
    reads; a kept.json from before 2026-12-25 names the engine's hash alone, which is no measure: the next keep is
    gated."""
    from regress import run_dev_decisions as dev

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        on = {"engine_hash": "abc", "measure": {"grader": "g"}, "settings": {"VECTORS": "v"}, "commit": "c", "dirty": False}
        dev.keep_reference("messy", [{"id": "a", "label": "right"}], folder=root, on=(on, root / "gate.json"))
        assert dev.kept_on("messy", root) == {key: on[key] for key in ("engine_hash", "measure", "settings")} and dev.kept_on("freshdev", root) is None
        held = json.loads((root / dev.KEPT_ON).read_text(encoding="utf-8"))
        assert held["messy"]["gate"].endswith("gate.json"), held
        (root / dev.KEPT_ON).write_text(json.dumps({"messy": {"engine_hash": "abc", "gate": None}}), encoding="utf-8")
        assert public.differing(dev.kept_on("messy", root), on) == ["no stamp of what was measured"]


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
                for name in (*public.GATE, "judge"):     # each read stamped as it began, both sides on one measure
                    (root / side / name / public.STAMP).write_text(json.dumps(
                        {"engine_hash": f"engine of {side}", "measure": {"grader": "g"}, "settings": {"VECTORS": "v"}, "commit": "c", "dirty": False}), encoding="utf-8")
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


def test_a_stamp_names_every_part_a_grade_depends_on():
    """The measurement review of 2026-12-25 (F3, F5): the engine's hash covered engine/ alone, so a run's stamp could
    not tell a grader, a loader, the importer, a set's files or a setting from another. A stamp names each part by its
    files' hash and the settings by their values; a change to one moves that part and no other; a line ending does not."""
    with tempfile.TemporaryDirectory() as folder, Gated(folder) as gated:
        root = gated.root
        before = public.stamp_now(root)
        assert set(before["measure"]) == {"grader", "loaders", "importer", "set files"} and set(before["settings"]) >= {"VECTORS", "DECISIONS_MODEL", "QUERY_MODEL", "sqlite"}
        # the interpreter and the packages a figure is read and computed with (the review of bf5aed31: one side read on
        # Python 3.14 and one on production's 3.11 were not told apart)
        import sys
        assert before["settings"]["python"] == f"{sys.version_info.major}.{sys.version_info.minor}" and "numpy" in before["settings"], before["settings"]
        elsewhere = {**before, "settings": {**before["settings"], "python": "3.11" if before["settings"]["python"] != "3.11" else "3.14"}}
        assert public.same_measure(before, elsewhere) == ["python"], public.same_measure(before, elsewhere)
        assert public.differing(before, public.stamp_now(root)) == []
        for name, part in (("regress/eval_sets.py", "grader"), ("web/public/lib/workbook-import.js", "importer"), ("regress/sets/sources.json", "set files"),
                           ("engine/rule.py", "engine")):
            held = (root / name).read_bytes()
            (root / name).write_bytes(held + b"CHANGED = 1\n")
            assert public.differing(before, public.stamp_now(root)) == [part], (name, public.differing(before, public.stamp_now(root)))
            (root / name).write_bytes(held.replace(b"\n", b"\r\n") if part != "engine" else held)     # a Windows checkout's line endings
            assert public.differing(before, public.stamp_now(root)) == [], name
            (root / name).write_bytes(held)
        other = {**before, "settings": {**before["settings"], "VECTORS": "bge-m3"}}
        assert public.differing(before, other) == ["VECTORS"] and public.same_measure(before, other) == ["VECTORS"]
        assert public.same_measure(before, {**before, "engine_hash": "another"}) == []
        assert public.differing(before, {"engine_hash": before["engine_hash"], "commit": "c", "dirty": False}) == ["no stamp of what was measured"]


def test_the_gate_refuses_two_sides_measured_otherwise():
    """F3: the gate paired stored grades. A base graded before a grader's fix beside a candidate graded after it read 2
    won, 1 lost where the engine's change was 0 won, 1 lost (DataBench's gate set, 2026-12-24). Two runs of the same
    answers whose grades another grader gave are refused, by the part that differs; so is a side with no stamp of what
    it was measured with, and a side whose own reads differ."""
    with tempfile.TemporaryDirectory() as folder, Gated(folder) as gated:
        root = gated.root
        same = [{"id": str(at), "kind": "answered", "engine": at != 9, "level": "likely_correct"} for at in range(10)]
        regraded = [{**row, "engine": True} for row in same]     # the same answers, question 9 graded right by another reader
        gated.read("base", rows=same)
        (root / "regress" / "eval_sets.py").write_text("GRADER = 2\n", encoding="utf-8")
        gated.read("candidate", rows=regraded)
        refused = _refused(gated.gate)
        assert refused and "grader" in refused and "measured otherwise" in refused, refused
        gated.read("base", rows=regraded)     # the base read again with the candidate's grader: judged, and nothing won
        record, _path = gated.gate()
        assert (record["wins"], record["losses"], record["verdict"]) == (0, 0, "kept, no accuracy gain claimed"), record
        assert record["measure"] == public.measure(root) and record["settings"] == public.settings(), record
        legacy = {"engine_hash": "old", "commit": "c", "dirty": False}     # a run from before the measure was stamped
        gated.read("old", rows=regraded, stamp=legacy)
        assert "no stamp of what was measured" in _refused(lambda: gated.gate(base="old"))
        gated.read("mixed", rows=regraded)
        (gated.work / "mixed" / public.GATE[0] / public.STAMP).write_text(json.dumps({**public.stamp_now(root), "engine_hash": "another"}), encoding="utf-8")
        assert "measured otherwise than its other reads (engine)" in _refused(lambda: gated.gate(candidate="mixed"))


def test_a_gate_says_whether_its_sides_read_numbers_alike():
    """The graders take a cell for a number as the sheet's own reader reads one (regress/answers.py), and that reader
    is the engine's: a candidate that changes it is graded by another reading than its base, and a win or a loss may
    be the reading's and not the answer's (the F3 of the measurement review, by another door). The reader's files are
    the engine's, so the gate cannot ask that they be the same; its record says whether they are."""
    with tempfile.TemporaryDirectory() as folder, Gated(folder) as gated:
        root = gated.root
        reader = root / "engine" / "sheet" / "values.py"
        reader.parent.mkdir(parents=True)
        reader.write_text("NUMBER = 1\n", encoding="utf-8", newline="\n")
        assert set(public.NUMBER_READING) == {"engine/sheet/grid.py", "engine/sheet/values.py"}
        gated.read("base")
        (root / "engine" / "rule.py").write_text("RULE = 2\n", encoding="utf-8")     # another engine, the same reader
        gated.read("candidate")
        record, _path = gated.gate()
        assert record[public.NUMBERS_READ] == "alike on both sides", record[public.NUMBERS_READ]
        reader.write_text("NUMBER = 2\n", encoding="utf-8", newline="\n")     # an engine that reads a number otherwise
        gated.read("reads")
        record, _path = gated.gate(candidate="reads")
        assert record[public.NUMBERS_READ].startswith("otherwise on each side") and record["verdict"] == "kept, no accuracy gain claimed", record
        reader.write_bytes(b"NUMBER = 2\r\n")     # a Windows checkout's line endings are the same reader
        assert public.stamp_now(root)[public.NUMBERS_READ] == public.set_stamp("reads", public.GATE[0])[public.NUMBERS_READ]

        def unnamed():     # a stamp that does not name the reading: nothing is said of what it cannot know
            return {name: value for name, value in public.stamp_now(root).items() if name != public.NUMBERS_READ}
        gated.read("early", stamp=unnamed())
        (root / "engine" / "rule.py").write_text("RULE = 3\n", encoding="utf-8")
        gated.read("later", stamp=unnamed())
        record, _path = gated.gate(base="early", candidate="later")
        assert record[public.NUMBERS_READ].startswith("not known"), record[public.NUMBERS_READ]


def test_a_gate_record_is_counted_again_from_its_runs():
    """F5: check_gate checked a record's verdict against the record's own counts, so a record edited by hand passed
    (wins raised with the verdict that goes with them). A keep counts the sets again from the runs the record names;
    a count that is not theirs, a run that is no longer the one judged, or a run that is not there, is refused."""
    with tempfile.TemporaryDirectory() as folder, Gated(folder) as gated:
        root = gated.root
        kept = public.stamp_now(root)
        gated.read("base")
        (root / "engine" / "rule.py").write_text("RULE = 2\n", encoding="utf-8")
        gated.read("candidate")
        record, path = gated.gate()
        assert public.check_gate(path, root, kept)["engine_hash"] == record["engine_hash"]
        name = public.GATE[0]
        raised = {**record, "sets": {**record["sets"], name: {**record["sets"][name], "wins": 9, "right": [9, 10]}}}
        raised.update(public.gate_verdict(raised["sets"]))     # a record whose counts give its verdict: "an accuracy gain"
        assert raised["verdict"] == "an accuracy gain"
        path.write_text(json.dumps(raised), encoding="utf-8")
        assert "not the ones its runs give" in _refused(lambda: public.check_gate(path, root, kept))
        path.write_text(json.dumps(record), encoding="utf-8")
        run = gated.work / "candidate" / name / "engine.jsonl"
        rows = [json.loads(line) for line in run.read_text(encoding="utf-8").splitlines()]
        run.write_text("".join(json.dumps({**row, "engine": True}) + "\n" for row in rows), encoding="utf-8")     # a grade moved after the gate
        assert "not the ones its runs give" in _refused(lambda: public.check_gate(path, root, kept))
        run.unlink()
        assert "no records" in _refused(lambda: public.check_gate(path, root, kept))


def test_a_change_to_a_grader_alone_is_kept_only_by_a_gate():
    """F5: check_gate returned at once when the engine's hash was unchanged, so a change under regress/ rewrote the dev
    reference with --keep and no gate (7126487b moved DataBench's grades so). The reference is kept on the whole
    measure: a changed grader, importer or setting needs the gate's record on these files, whose base is the engine the
    reference was kept on."""
    with tempfile.TemporaryDirectory() as folder, Gated(folder) as gated:
        root = gated.root
        kept = public.stamp_now(root)
        (root / "regress" / "eval_sets.py").write_text("GRADER = 2\n", encoding="utf-8")
        refused = _refused(lambda: public.check_gate(None, root, kept))
        assert refused and "grader" in refused and "--gate" in refused, refused
        gated.read("base")
        gated.read("candidate")     # both read with the new grader, on the kept engine: nothing won or lost
        _record, path = gated.gate()
        assert public.check_gate(path, root, kept)["measure"]["grader"] != kept["measure"]["grader"]
        # a base that is another engine than the one the reference was kept on is no base for this keep
        gated.read("elsewhere", stamp={**public.stamp_now(root), "engine_hash": "another engine"})
        _record, path = gated.gate(base="elsewhere")
        assert "base is not the engine the reference was kept on" in _refused(lambda: public.check_gate(path, root, kept))


def test_the_gate_reports_the_answers_a_change_adds():
    """Class 5, M1: of 1,164 dev answers served unmarked on 2026-12-25, the 24 the engine added since launch were wrong
    6 times and the 1,140 before them 38 times; the total moved from 3.4% to 3.8% and said nothing of it. The record
    holds, beside the total, the answers the candidate gives unmarked that the base did not and how many are wrong,
    and the same of its other unmarked answers; the verdict is the rule's as before."""
    with tempfile.TemporaryDirectory() as folder, Gated(folder) as gated:
        base = [{"id": str(at), "kind": "warned" if at < 4 else "answered", "engine": at != 9, "level": "likely_wrong" if at < 4 else "likely_correct"} for at in range(10)]
        candidate = [{"id": str(at), "kind": "answered", "engine": at not in (0, 9), "level": "likely_correct"} for at in range(10)]
        gated.read("base", rows=base)
        gated.read("candidate", rows=candidate)
        record, _path = gated.gate()
        name = public.GATE[0]
        assert record["sets"][name]["added"] == [4, 1] and record["sets"][name]["unmarked"] == [6, 10], record["sets"][name]
        assert record["added"] == {"answers": 12, "unmarked wrong": 3, "share": 0.25}, record["added"]
        assert record["the candidate's other unmarked answers"] == {"answers": 19, "unmarked wrong": 3, "share": round(3 / 19, 4)}, record
        assert record["unmarked wrong"] == [3, 6] and record["verdict"] == "not kept", record


def test_the_gate_reports_the_right_answers_a_change_warns_of_or_retries():
    """The keep rule counts the wrong answers given with no warning. The mark's last step (an answer set against the
    sheet's other layouts and its own lists' other choices, and marked by whether the sheet holds what is asked,
    2026-12-28) lowered that count and was kept, while on the never-read questions the right answers retried at once
    went from 19 to 46 and the right ones warned of from 72 to 100: a retry takes a right answer's place unasked, and
    the record said nothing of either (2026-12-29). Beside the verdict, and never decided on, the record holds the four
    counts of the engine's first answers on each side: right with no warning, wrong with no warning, right but warned
    of, right but retried at once."""
    with tempfile.TemporaryDirectory() as folder, Gated(folder) as gated:
        marked = lambda at: {"kind": "erred", "level": "very_likely_wrong"} if at < 3 else {"kind": "warned", "level": "likely_wrong"} if at in (3, 9) else {"kind": "answered", "level": "likely_correct"}     # noqa: E731
        gated.read("base")     # ten answers given with no warning, the last one wrong
        gated.read("candidate", rows=[{"id": str(at), "engine": at != 9, **marked(at)} for at in range(10)],
                   judge=[{"id": "j", "first": "answer", "final": "answer", "first_right": True, "final_right": False, "level": "very_likely_wrong"}])
        record, _path = gated.gate()
        name, sets = public.GATE[0], len(public.GATE)
        assert record["sets"][name]["right warned"] == [0, 1] and record["sets"][name]["right retried"] == [0, 3], record["sets"][name]
        assert record["sets"]["judge half"]["right warned"] == [0, 0] and record["sets"]["judge half"]["right retried"] == [0, 1], record["sets"]["judge half"]
        assert record["four counts"] == {"right unwarned": [9 * sets + 1, 5 * sets], "wrong unwarned": [sets, 0], "right warned": [0, sets],
                                         "right retried": [0, 3 * sets + 1]}, record["four counts"]
        assert record["verdict"] == "kept, no accuracy gain claimed", "the rule is as it was: the counts stand beside it"
        # a record whose counts do not add up is refused
        broken = {**record["sets"], name: {**record["sets"][name], "right retried": [0, 30]}}
        assert "do not add up" in _refused(lambda: public.gate_verdict(broken))


def test_each_engine_judged_against_a_base_is_a_look():
    """F6: on the night of 2026-12-23 the never-read sets were read four times while one batch was reshaped, and the
    last read's verdict was written as if it were the first. The record counts the engines judged against its base,
    its own counted: a second judging of the same engine is no new look, another engine is."""
    with tempfile.TemporaryDirectory() as folder, Gated(folder) as gated:
        root = gated.root
        gated.read("base")
        seen = []
        for at, run in enumerate(("first", "second", "third")):
            (root / "engine" / "rule.py").write_text(f"RULE = {at + 2}\n", encoding="utf-8")
            gated.read(run)
            seen.append(gated.gate(candidate=run)[0]["looks"])
        assert seen == [1, 2, 3] and gated.gate(candidate="second")[0]["looks"] == 3, seen
        held = [json.loads(line) for line in (public.GATES / public.LOOKS).read_text(encoding="utf-8").splitlines()]
        assert len(held) == 3 and len({row["engine_hash"] for row in held}) == 3 and {row["base_engine_hash"] for row in held} == {held[0]["base_engine_hash"]}, held


def test_a_runs_stamp_is_kept_with_its_records():
    """F5: keep packed a run's records alone, so a committed run named nothing it was measured with and a gate judged
    from a clone hashed the clone. The stamp is kept beside the records and read from there."""
    import contextlib
    import io

    with tempfile.TemporaryDirectory() as folder, Gated(folder) as gated:
        gated.read("candidate")
        name = public.GATE[0]
        with contextlib.redirect_stdout(io.StringIO()):
            public.keep("candidate")
        kept = public.PUBLIC / "records" / "candidate" / name
        assert (kept / "engine.jsonl.gz").exists() and json.loads((kept / public.STAMP).read_text(encoding="utf-8")) == public.stamp_now(gated.root)
        (gated.work / "candidate" / name / public.STAMP).unlink()
        assert public.set_stamp("candidate", name) == public.stamp_now(gated.root)


def _one(rows, kind):
    """The one value a result answers a key with (regress/answers.py answer_choices), or None where it answers with
    none or with several."""
    from regress.answers import answer_choices
    choices = answer_choices(rows, kind)
    return choices[0] if len(choices) == 1 else None


def _several(rows, kind, items=None):
    """A result's answer to a key of several values, its first reading (regress/answers.py answer_readings)."""
    from regress.answers import answer_readings
    return next(iter(answer_readings(rows, kind, items)), [])


def test_one_reader_says_which_cells_of_a_result_are_its_answer():
    """The measurement review of 2026-12-25 (F4): each grader read the answer by a rule of its own. One reader
    (regress/answers.py): a number key is answered by the first column of numbers, a text key by the first column of
    text, any other by the first column; a cell is a number only where the whole cell is one; a key of one value is
    answered by one value."""
    from regress.answers import FIRST, NUMBER, TEXT, answer_choices, kind_of, number_of, numbers_of

    assert number_of("1,234.5") == 1234.5 and number_of("$12") == 12 and number_of("(5)") == -5
    assert number_of("25%") == 0.25 and numbers_of("25%") == (0.25, 25.0) and numbers_of("7") == (7.0,) and numbers_of("B2") == ()
    assert all(number_of(cell) is None for cell in ("Route 66", "B2", "S1", "", None, True, "1,200 USD", "1e999"))
    # a number: never cut out of a label; the figure beside a name; the answer first where two numbers stand
    assert _one([["Route 66"]], NUMBER) is None and _one([["B2", 16]], NUMBER) == 16
    assert _one([["Andre Drummond", 1247]], NUMBER) == 1247 and _one([[1234.5, 17]], NUMBER) == 1234.5
    assert _one([[2019, 5321]], NUMBER) == 2019 and _one([[999.0, 17]], NUMBER) == 999.0
    # a text: the name beside its figure, whichever stands first; one value from several rows only where they agree
    assert _one([[5, "Adair"]], TEXT) == "Adair" and _one([["Adair", 5]], TEXT) == "Adair"
    assert _one([["Adair"], ["Boone"], ["Clay"]], TEXT) is None and _one([[5], [9], [11]], NUMBER) is None
    assert _one([["Adair", 3], ["adair ", 4]], TEXT) == "Adair" and _one([[7.0], ["7"]], NUMBER) == 7.0
    assert _one([], NUMBER) is None and _one([[None, ""]], FIRST) is None
    # a key that is text to its set and written as the sheet writes a number is answered by the first column
    assert _one([[5]], TEXT) == 5 and _one([["41(11)", 3]], TEXT) == "41(11)" and _one([["Adair", "41(11)"]], TEXT) == "Adair"
    # the tied lines of a rank are each an answer to a key that names one of them, and to no other key; rows with their
    # own figures, or with nothing beside them, are a listing
    pokemon = [["Shuckle", 5.0], ["Munchlax", 5.0], ["Pyukumuku", 5.0]]
    assert answer_choices(pokemon, TEXT, tied=True) == ["Shuckle", "Munchlax", "Pyukumuku"] and answer_choices(pokemon, TEXT) == []
    assert _one(pokemon, TEXT) is None and _one(pokemon, NUMBER) == 5.0
    assert answer_choices([["Shuckle", 5.0], ["Munchlax", 6.0]], TEXT, tied=True) == [] and answer_choices([["Adair"], ["Boone"]], TEXT, tied=True) == []
    assert answer_choices([["Shuckle", 5.0], [None, 5.0]], TEXT, tied=True) == ["Shuckle"] and answer_choices([["Adair", 3]], TEXT) == ["Adair"]
    # any other key: the first column, whatever it holds
    assert _one([["FY 2023", 512]], FIRST) == "FY 2023" and _one([[2020, 3]], FIRST) == 2020
    # several values: every row's answer cell, or one row's cells of the key's kind
    assert _several([["B2"], ["S1"]], NUMBER) == [] and _several([["B2", 7], ["S1", 4]], NUMBER) == [7, 4]
    assert _several([["Ann", 1247, 2019], ["Bob", 1232, 2018]], NUMBER) == [1247, 1232]
    assert _several([["Ann", 1247, 2019], ["Bob", 1232, 2018]], TEXT) == ["Ann", "Bob"]
    assert _several([["canada", 12.3, 4.5]], NUMBER, items=2) == [12.3, 4.5] and _several([["a", "b", 3]], TEXT, items=2) == ["a", "b"]
    assert _several([["x", None], [None, None], ["y", 2]], TEXT) == ["x", "y"]
    assert kind_of(["2", 1]) == NUMBER and kind_of(["a", "b"]) == TEXT and kind_of(["a", 1]) == FIRST
    # a key's kind is its own set's reading of it, where the set has one
    assert kind_of(["£5"]) == NUMBER and kind_of(["£5"], lambda value: None) == TEXT


def test_the_graders_read_the_answer_through_the_one_reader():
    """F4's three verdicts that were wrong on 2026-12-25, each with its contrast: DataBench read "Route 66" as 66 and
    the labels "B2", "S1" as 2 and 1; messy read 1234.5 with a count of 17 beside it as 17."""
    import importlib.util
    if importlib.util.find_spec("pandas") is None:
        print("SKIP: the graders need pandas")
        return
    from regress.eval_sets import databench_grader, fresh_grade, hitab_grader
    from regress.messy_cases import grade

    assert not databench_grader("number", "66")([["Route 66"]]) and databench_grader("number", "66")([["Route", 66]])
    assert not databench_grader("list[number]", "[2, 1]")([["B2"], ["S1"]]) and databench_grader("list[number]", "[2, 1]")([["B2", 2], ["S1", 1]])
    assert grade(("scalar", 1234.5), {"result": {"rows": [[1234.5, 17]]}})[0] == "right"
    assert grade(("scalar", 17), {"result": {"rows": [[999.0, 17]]}})[0] == "wrong" and grade(("scalar", 17), {"result": {"rows": [["Ann", 17]]}})[0] == "right"
    # the same answer, the same verdict on every set
    for rows, right in (([["Andre Drummond", 1247]], True), ([[5], [9], [11]], False), ([["Route 1247"]], False)):
        gold = 5 if rows[0][0] == 5 else 1247
        assert databench_grader("number", str(gold))(rows) == right, rows
        assert fresh_grade(rows, "number", gold) == right, rows
        assert hitab_grader([gold])(rows) == right, rows
        assert (grade(("scalar", gold), {"result": {"rows": rows}})[0] == "right") == right, rows
    assert not databench_grader("category", "Adair")([["Adair"], ["Boone"], ["Clay"]]) and databench_grader("category", "Adair")([["Adair", 3]])
    # DataBench dev 051_Pokemon/9, "Which Pokémon has the lowest speed stat?": three tie at 5 and the key names the first
    tied = [["Shuckle", 5.0], ["Munchlax", 5.0], ["Pyukumuku", 5.0]]
    for official in (True, False):
        assert databench_grader("category", "Munchlax", official=official)(tied) and not databench_grader("category", "Pikachu", official=official)(tied)
        assert not databench_grader("category", "Shuckle", official=official)([["Shuckle", 5.0], ["Munchlax", 6.0]])
    # a fresh set's question has one right answer (the set's own rule): rows that tie are no answer to it
    assert not fresh_grade(tied, "name", "Pyukumuku") and not fresh_grade([["Shuckle", 5.0], ["Munchlax", 6.0]], "name", "Shuckle")
    assert fresh_grade([[5, "Adair"]], "name", "Adair") and not fresh_grade([["Adair"], ["Boone"]], "name", "Adair")
    assert hitab_grader([12.3])([["canada", 12.3]]) and hitab_grader([12.3, 4.5])([["canada", 12.3, 4.5]])


def _graders(key):
    """{a grader's name: its verdict on rows} for a key of one number, every set's own."""
    from regress.eval_sets import databench_grader, fresh_grade, hitab_grader, wtq_grader
    from regress.messy_cases import grade
    return {"fresh": lambda rows: fresh_grade(rows, "number", key),
            "DataBench": databench_grader("number", key),
            "DataBench, official": databench_grader("number", key, official=True),
            "HiTab": hitab_grader([key]),
            "WikiTableQuestions": wtq_grader(str(key)),
            "messy": lambda rows: grade(("scalar", key), {"result": {"rows": [list(row) for row in rows]}})[0] == "right"}


def test_a_number_is_what_the_sheets_reader_reads():
    """The review of bf5aed31 (R1). The one reader took a cell for a number by the fresh sets' own parser ("$" before a
    number and no other mark), and each grader then read the chosen cell again by a parser of its own. An answer takes
    a cell from the sheet as the sheet writes it (engine/program/execute.py answered), so "what is the highest price"
    on a list in pounds, answered £7.50, was graded wrong on every set; so were ¥1,500, "7.50 USD", "2,100 tons" and
    "50(3)", each a number to the sheet, and WikiTableQuestions' dev nt-13784, "what number of acts does il giustino
    have?", answered "5 acts" for the key 5. A cell is a number where the sheet's own reader reads the whole cell as
    one (engine/sheet/grid.py read_cell), the same number, and a number key's answer reaches its grader as that
    number. Contrast: a label holding a digit stays text, and so does a name that begins with a figure beside the
    figure it stands for."""
    import importlib.util

    from engine.sheet.grid import read_cell
    from engine.sheet.names import V_NUMBER
    from regress.answers import NUMBER, TEXT, answer_choices, answer_readings, number_of, row_numbers

    written = ("£5.00", "€1,234.50", "¥1,500", "$0.40", "(12.50)", "−6", "5-", "41(11)", "38 (100)", "12%", "–0.4%", "1e3", ".5", "5.",
               "Route 66", "B2", "S1", "1,23", "3–2", "10:30", "2019-04-30", "#N/A", "-", "n/a", "12 Angry Men", "2,100 tons", "7.50 USD", "–1954",
               "USD 5.00", "1.234,56", "5k", "1st", "No. 5", "5 of 10", "1/2")
    for text in written:     # one definition: what the sheet reads as a number, and nothing else
        cell = read_cell(1, 1, text, None, False)
        assert number_of(text) == (cell.value if cell is not None and cell.kind == V_NUMBER else None), (text, number_of(text), cell)
    assert number_of("£5.00") == 5 and number_of("€1,234.50") == 1234.5 and number_of("(12.50)") == -12.5 and number_of("41(11)") == 41
    assert all(number_of(text) is None for text in ("Route 66", "B2", "1,23", "12 Angry Men", "2,100 tons", "7.50 USD", "USD 5.00"))
    # a number key's answer is the number itself, read once: no grader reads the written cell again
    assert _one([["£7.50"]], NUMBER) == 7.5 and _one([["Gadget", "£7.50"]], NUMBER) == 7.5 and _one([["Gadget", "£7.50"]], TEXT) == "Gadget"
    assert _several([["Widget", "£5.00"], ["Gadget", "£7.50"]], NUMBER) == [5.0, 7.5]
    # a percent is the fraction the sheet holds and the figure it writes: a number key is answered by either
    assert answer_choices([["30%"]], NUMBER) == [0.3, 30.0] and answer_readings([["12%"], ["30%"]], NUMBER) == [[0.12, 0.3], [12.0, 30.0]]
    assert answer_readings([["Ann", 3.0], ["Bob", 4.0]], NUMBER) == [[3.0, 4.0]] and answer_readings([["Ann"], ["Bob"]], TEXT) == [["Ann", "Bob"]]
    # a figure with its unit after it is a number where the result holds no column of numbers and the column's cells
    # state one unit, as the sheet's column of them does; to a text key it is text
    assert _one([["2,100 tons"]], NUMBER) == 2100 and _one([["Gadget", "7.50 USD"]], NUMBER) == 7.5 and _one([["5 acts"]], NUMBER) == 5
    assert _several([["a", "2,100 tons"], ["b", "900 tons"]], NUMBER) == [2100.0, 900.0] and _several([["2,100 tons"], ["900 kg"]], NUMBER) == []
    assert _one([["12 Angry Men", 1957.0]], NUMBER) == 1957 and _one([["12 Angry Men", 1957.0]], TEXT) == "12 Angry Men"
    assert _one([["5 acts"]], TEXT) == "5 acts" and _one([["2,100 tons", "Gadget"]], TEXT) == "2,100 tons"
    assert _several([["canada", "12.3 tons", "4.5 knots"]], NUMBER, items=2) == [12.3, 4.5] and _several([["3 tons", 5.0, 7.0]], NUMBER, items=2) == [5.0, 7.0]
    # a breakdown's line read alone: its label, then every number its cells state
    assert row_numbers(["North", "£1,200", "25%"]) == [[], [1200.0], [0.25, 25.0]] and row_numbers(["Ship A", "2,100 tons"]) == [[], [2100.0]]
    assert row_numbers(["12 Angry Men", 1957.0]) == [[], [1957.0]] and row_numbers(["Route 66", "B2"]) == [[], []]
    if importlib.util.find_spec("pandas") is None:
        print("SKIP (in part): the graders need pandas")
        return
    from regress.eval_sets import databench_grader, fresh_grade, hitab_grader
    from regress.messy_cases import grade
    right = [([["£7.50"]], 7.5), ([["Gadget", "£7.50"]], 7.5), ([["¥1,500"]], 1500), ([["€1,234.50"]], 1234.5), ([["(12.50)"]], -12.5), ([["50(3)"]], 50),
             ([["7.50 USD"]], 7.5), ([["2,100 tons"]], 2100), ([["5 acts"]], 5), ([["30%"]], 30), ([["30%"]], 0.3), ([["12 Angry Men", 1957.0]], 1957),
             ([["$7.50"]], 7.5), ([[7.5]], 7.5)]
    wrong = [([["£7.50"]], 7), ([["Route 66"]], 66), ([["B2"]], 2), ([["2,100 tons"]], 2), ([["12 Angry Men", 1957.0]], 12), ([["30%"]], 3), ([["USD 5.00"]], 5)]
    for rows, key in right:
        said = {name: bool(grade_of(rows)) for name, grade_of in _graders(key).items()}
        assert all(said.values()), (rows, key, said)
    for rows, key in wrong:
        said = {name: bool(grade_of(rows)) for name, grade_of in _graders(key).items()}
        assert not any(said.values()), (rows, key, said)
    # several numbers: a list of prices, a list holding a percent, one row's figures
    prices = [["Widget", "£5.00"], ["Gadget", "£7.50"]]
    for official in (True, False):
        assert databench_grader("list[number]", "[5.0, 7.5]", official=official)(prices) and not databench_grader("list[number]", "[5.0, 7.0]", official=official)(prices)
        assert databench_grader("list[number]", "[4120, 12.5]", official=official)([["2021/22", "4,120"], ["COVID-19", "12.5%"]])
        assert databench_grader("list[number]", "[4120, 0.125]", official=official)([["2021/22", "4,120"], ["COVID-19", "12.5%"]])
    assert fresh_grade(prices, "list", [5, 7.5]) and fresh_grade([["a", "12%"], ["b", "30%"]], "list", [12, 30]) and fresh_grade([["a", "12%"], ["b", "30%"]], "list", [0.12, 0.3])
    assert not fresh_grade([["a", "12%"], ["b", "30%"]], "list", [0.12, 30]) and hitab_grader([5, 7.5])(prices) and hitab_grader([12.3, 4.5])([["canada", "12.3%", "4.5%"]])
    # a number as small or as large as a float prints with an exponent reaches the official comparison in plain
    # digits: it keeps a response's digits, "." and "-", and read "1e-05" as no number and "1.5e+16" as 1.516
    assert databench_grader("number", "0.00001", official=True)([[1e-05]]) and databench_grader("number", "15000000000000000", official=True)([[1.5e16]])
    assert not databench_grader("number", "1.516", official=True)([[1.5e16]])
    # a breakdown's figures in pounds and a share written as a percent, on messy
    assert grade(("groups", {"North": 1200.0, "South": 950.5}), {"result": {"rows": [["North", "£1,200"], ["South", "£950.50"]]}})[0] == "right"
    assert grade(("groups", {"North": 25.0}), {"result": {"rows": [["North", "25%"]]}})[0] == "right" and grade(("groups", {"North": 0.25}), {"result": {"rows": [["North", "25%"]]}})[0] == "right"
    assert grade(("groups", {"North": 1300.0}), {"result": {"rows": [["North", "£1,200"]]}})[0] == "wrong"
    assert grade(("groups", {"Ship A": 2100.0}), {"result": {"rows": [["Ship A", "2,100 tons"]]}})[0] == "right"
    assert grade(("groups", {"2019": 5.0, "2020": 7.5}), {"result": {"rows": [[2019, "£5.00"], [2020, "£7.50"]]}})[0] == "right"
    assert grade(("pairs", {("North", "Q1"): 1200.0}), {"result": {"rows": [["North", "Q1", "£1,200"]]}})[0] == "right"


def test_tied_lines_share_a_figure():
    """The review of bf5aed31 (R2). Rows that differ in the answer cell and agree in every other cell were read as the
    tied lines of a rank, each as right as the one a key names, on every set that asks one value. A filtered listing
    that shows its filter has that shape: every line of a category ("Ann, Sales", "Bob, Sales", "Cy, Sales") was right
    for "which is the highest" where the key is one of them, every price beside one label for "the highest price", and
    on dev two listed answers of fresh dev FD-0521, "Between Berks County and Bucks County, which recorded a higher
    number of RSV cases?", both counties beside one day, were right for the key Berks, and one of DataBench's
    060_Bakery/9. The tied lines of a rank share its figure: the cells beside the answer must hold a number. And a tie
    answers only a key that names one of a tie's lines, which DataBench's keys do; a fresh set's question has one
    right answer by the set's own rule, and a messy key holds every label it accepts (on fresh dev 86 listed answers
    were right only as a tie, none of them a tie the data holds). What the rows cannot tell is a listing beside one
    constant number (the lines of a year, the year shown) from a tie at that number."""
    import importlib.util

    from regress.answers import NUMBER, TEXT, answer_choices

    listing = [["Ann", "Sales"], ["Bob", "Sales"], ["Cy", "Sales"]]
    prices = [[5.0, "x"], [7.0, "x"], [9.0, "x"]]
    counties = [["BERKS", "2026-10-04"], ["BUCKS", "2026-10-04"]]
    assert answer_choices(listing, TEXT, tied=True) == [] and answer_choices(prices, NUMBER, tied=True) == [] and answer_choices(counties, TEXT, tied=True) == []
    # one step past the review's rows: two constant texts, a constant yes or no, a third cell that differs
    assert answer_choices([["Ann", "Sales", "EU"], ["Bob", "Sales", "EU"]], TEXT, tied=True) == [] and answer_choices([["Ann", "True"], ["Bob", "True"]], TEXT, tied=True) == []
    assert answer_choices([["Ann", 2.0, "EU"], ["Bob", 2.0, "US"]], TEXT, tied=True) == []
    # the tied lines of a rank: the figure beside the names, before them, or written with its unit
    assert answer_choices([["Ann", 2.0], ["Bob", 2.0]], TEXT, tied=True) == ["Ann", "Bob"] and answer_choices([[2.0, "Ann"], [2.0, "Bob"]], TEXT, tied=True) == ["Ann", "Bob"]
    assert answer_choices([["Ship A", "2,100 tons"], ["Ship B", "2,100 tons"]], TEXT, tied=True) == ["Ship A", "Ship B"]
    assert answer_choices([[2019, 500.0], [2021, 500.0]], NUMBER, tied=True) == [2019.0, 2021.0]
    assert answer_choices([["Ann", "Sales", 2.0], ["Bob", "Sales", 2.0]], TEXT, tied=True) == ["Ann", "Bob"]
    assert answer_choices([["Ann", 2023], ["Bob", 2023]], TEXT, tied=True) == ["Ann", "Bob"]     # the limit: a year every line shares reads as their figure
    # a key of a set that asks one right answer is answered by one value, never by a tie
    assert answer_choices([["Ann", 2.0], ["Bob", 2.0]], TEXT) == [] and answer_choices([[2019, 500.0], [2021, 500.0]], NUMBER) == []
    assert answer_choices([["Ann", 500.0], ["Bob", 500.0]], NUMBER) == [500.0]
    if importlib.util.find_spec("pandas") is None:
        print("SKIP (in part): the graders need pandas")
        return
    from regress.eval_sets import databench_grader, fresh_grade
    from regress.messy_cases import grade
    for official in (True, False):
        assert not databench_grader("category", "Bob", official=official)(listing) and not databench_grader("number", 9, official=official)(prices)
        assert not databench_grader("category", "BERKS", official=official)(counties)
        assert databench_grader("category", "Bob", official=official)([["Ann", 2.0], ["Bob", 2.0]]) and not databench_grader("category", "Cy", official=official)([["Ann", 2.0], ["Bob", 2.0]])
    assert not fresh_grade(listing, "name", "Bob") and not fresh_grade(prices, "number", 9) and not fresh_grade(counties, "name", "BERKS")
    assert not fresh_grade([["Ann", 2.0], ["Bob", 2.0]], "name", "Bob") and fresh_grade([["Bob", 2.0]], "name", "Bob")
    assert grade(("scalar", 9), {"result": {"rows": prices}})[0] == "wrong" and grade(("scalar", 2019), {"result": {"rows": [[2019, 500.0], [2021, 500.0]]}})[0] == "wrong"
    assert grade(("scalar", 500), {"result": {"rows": [["Ann", 500.0], ["Bob", 500.0]]}})[0] == "right"


def test_a_published_grader_stays_the_measure():
    """The review of dev's misses at b35ef9a6 (2026-12-25) filed 25 of 170 as the key's or the grader's fault. Read
    against their tables, the served answer of 16 is the table's own; the reader grades them wrong all the same,
    because a published grader does: it adds no rule to one beyond the answer's column, a number as the sheet reads
    it and DataBench's tie, so a wrong key is reported and never graded around. WikiTableQuestions' evaluator compares
    a truth value by its word (nt-1512, "any person can petition matters 2 and 17. true or false?", answered Yes for
    the key true), every value of a key (nt-1995, "which nation won gold but did not win silver?": the United States
    and Ecuador both, the key names one; nt-10814, "name a state listed at least 4 times": six are), a number as it
    stands (nt-10597: the average is 1.0286, the key 1) and a word as written (nt-1582: W for the key win). DataBench's
    comparison reads a yes as true, counts a list's items before it compares them (054_Joe/15: one author on two lines
    for a key that holds him once) and reads a month as a date (061_Disneyland/10: the earliest month, 2010-05, for a
    key that is the smallest text, 2010-12)."""
    import importlib.util
    if importlib.util.find_spec("pandas") is None:
        print("SKIP: the graders need pandas")
        return
    from regress import wtq_evaluator
    from regress.databench_compare import default_compare
    from regress.eval_sets import databench_grader, wtq_grader

    def published(cells, key):     # WikiTableQuestions' evaluator alone, on the answer's cells as they are written
        return wtq_evaluator.check_denotation(wtq_evaluator.to_value_list(key.split("|")), wtq_evaluator.to_value_list(cells))

    cases = [([["Yes"]], "true", False), ([["True"]], "true", True), ([["Yes"]], "yes", True), ([["No"]], "false", False),
             ([["United States"], ["Ecuador"]], "United States", False), ([["United States"]], "United States", True),
             ([["TX"], ["FL"], ["GA"], ["LA"], ["AL"], ["MS"]], "TX", False), ([["TX"]], "TX", True),
             ([[1.0285714285714285]], "1", False), ([[1.0]], "1", True), ([["W", 6]], "win", False),
             ([["Yordan Miliev"], ["Ivo Ivanov"]], "Serginho Greene|Yordan Miliev|Ivo Ivanov", False)]
    for rows, key, right in cases:
        assert bool(wtq_grader(key)(rows)) == right, (rows, key)
        assert bool(published([str(row[0]) for row in rows], key)) == right, (rows, key)
    for official in (True, False):
        # a truth value is read by its set's own rule: DataBench's comparison takes a yes for true
        assert databench_grader("boolean", "True", official=official)([["Yes"]]) and not databench_grader("boolean", "False", official=official)([["Yes"]])
        one_author = databench_grader("list[category]", "['Joe Biden'']", official=official)
        assert not one_author([["Joe Biden", 205169.0], ["Joe Biden", 101314.0]]) and one_author([["Joe Biden", 205169.0]])
        assert not databench_grader("category", "2010-12", official=official)([["2010-05-01"]]) and databench_grader("category", "2010-12", official=official)([["2010-12-01"]])
        assert not databench_grader("number", "383", official=official)([[22, "KamalaHarris"]])
    assert not default_compare("['Joe Biden', 'Joe Biden']", "['Joe Biden'']", "list[category]") and default_compare("['Joe Biden']", "['Joe Biden'']", "list[category]")
    assert not default_compare("2010-05-01", "2010-12", "category") and default_compare("Yes", "True", "boolean")


def test_a_key_its_set_reads_otherwise_than_the_sheet_is_answered_as_it_is_written():
    """The max review's report of 2026-12-29. WikiTableQuestions' evaluator reads a key by its CoreNLP canonical form:
    "4th" is the number 4. The one reader (bf5aed31, 2026-12-25) then took the answer from the first column of
    numbers, and "4th" is text to the sheet, so the answer "4th" was graded wrong for the key "4th" (training nt-1023,
    "what was the highest that german silva placed in an international race after 1995?"; nt-8628, "2nd"; nt-8720,
    "4th"; nt-13825, "2 p.m."). The published evaluator takes it, an answer written as the key is being right to it
    (wtq_evaluator Value.match), and so did the grader until that day, when it read each row's first cell. Of the
    training split's 14,152 keys, the key's own text was graded wrong for 72 given alone ("3rd", "#10", "29g") and
    for 332 with a number after it ("74 years" beside a year: the year was read). The mirror: a key the evaluator
    reads as text and the sheet as a number ("£750", "40(2)": 8 of those keys), where the name after it was read; and
    HiTab's own number, to which "1.115 (0.521" is text and to the sheet a number. So a key is looked for in the
    column its set's reading of it names and, where the sheet reads the key's own text as another kind, in that kind's
    column too, as the result writes it. The published evaluator also drops a citation mark and a closing parenthesis
    from what it is given, so "129*" answers the key 129 (nt-5538, "how many laps did tony stewart race in 2012?")
    and "1997 (Jan)" the key 1997 (nt-6217, "what was the last year that ind had a winner?"), each text to the sheet
    in a result with no column of numbers: WikiTableQuestions' grader hands the evaluator each row's first cell as
    well, and so takes every answer the evaluator takes alone. And a figure under a note's mark or written as the
    place it names is a number to the sheet in a column of its like (engine/sheet/values.py marked_number), so where a
    result holds no column of numbers, its first column of such figures answers a number key too, as the result
    writes it: nt-510, "what was the ranking in each november game?", key "#2", answered with each game's day and
    then "#2", was counted wrong. Contrast: no number is cut out of an answer ("4th" does not answer the key 4, alone
    or after a name), such a figure beside the result's own column of numbers is not read, a key answered by another
    figure stays wrong, and a date keeps the first column."""
    from regress import wtq_evaluator
    from regress.answers import FIRST, NUMBER, TEXT, answer_readings, written_kind
    from regress.eval_sets import hitab_grader, wtq_grader

    # the reader: the kind of the key's own text to the sheet, where its set's reading names another column
    assert written_kind(["4th"], NUMBER) == TEXT and written_kind(["£750"], TEXT) == NUMBER and written_kind(["4th", "5"], NUMBER) == FIRST
    assert written_kind(["4"], NUMBER) is None and written_kind(["Ann"], TEXT) is None and written_kind(["4th"], FIRST) is None
    assert answer_readings([["4th"]], NUMBER) == [] and answer_readings([["4th"]], NUMBER, key=["4th"]) == [["4th"]]
    assert answer_readings([["4th", 2008.0]], NUMBER) == [[2008.0]] and answer_readings([["4th", 2008.0]], NUMBER, key=["4th"]) == [[2008.0], ["4th"]]
    assert answer_readings([["£750", "Widget"]], TEXT, key=["£750"]) == [["Widget"], ["£750"]]
    # a key both read alike is answered as before, and one reading is never given twice
    assert answer_readings([["Widget", "£750"]], TEXT, key=["Widget"]) == [["Widget"]] and answer_readings([[4.0]], NUMBER, key=["4"]) == [[4.0]]
    assert answer_readings([[4.0]], NUMBER, key=["4th"]) == [[4.0]] and answer_readings([[1.0, "4th"]], FIRST, key=["4th"]) == [[1.0]]
    # a number key's figure under a mark or written as a place: its column, where the result holds no column of numbers
    assert answer_readings([["Silva", "4th"]], NUMBER) == [] and answer_readings([["Silva", "4th"]], NUMBER, key=["4th"]) == [["Silva"], ["4th"]]
    assert answer_readings([["Stewart", "129*"]], NUMBER, key=["129"]) == [["129*"]] and answer_readings([["Silva", "4th", 2008.0]], NUMBER, key=["4"]) == [[2008.0]]
    assert answer_readings([["Stewart", "129*"]], TEXT, key=["Stewart"]) == [["Stewart"]] and answer_readings([["Silva", "Kenya"]], NUMBER, key=["4"]) == []

    def published(cells, key, canon):     # WikiTableQuestions' evaluator alone, on the answer's cells as they are written
        gold = wtq_evaluator.to_value_list(key.split("|"), canon.split("|"))
        return wtq_evaluator.check_denotation(gold, wtq_evaluator.to_value_list(cells))

    cases = [("4th", "4.0", [["4th"]], True), ("2nd", "2.0", [["2nd"]], True), ("2 p.m.", "2.0", [["2 p.m."]], True),
             ("4th", "4.0", [["4th", 2008.0]], True), ("74 years", "74.0", [["74 years", 1998.0]], True),
             ("4th", "4.0", [[4.0]], True), ("4th", "4.0", [["Silva", 4.0]], True),     # by the number it is, as before
             ("4th", "4.0", [["5th"]], False), ("4", "4.0", [["4th"]], False),
             ("£750", "£750", [["£750", "Widget"]], True), ("£750", "£750", [["Widget", "£750"]], True),
             ("£750", "£750", [["£700", "Widget"]], False), ("£750", "£750", [[750.0]], False),
             ("September 11, 2005", "2005-09-11", [["2005-09-11"]], True),
             ("September 11, 2005", "2005-09-11", [[1.0, "2005-09-11", "Indianapolis Colts"]], False),
             # the evaluator's own reading of what is written: each row's first cell, a note after the figure dropped
             ("129", "129.0", [["129*"]], True), ("1997", "1997.0", [["1997 (Jan)", "13th"]], True), ("1997", "1997.0", [["1997 (Jan)", 13.0]], True),
             ("129", "129.0", [["130*"]], False),
             # a figure under a mark or written as a place after its line's name, in a result with no column of numbers
             ("4th", "4.0", [["Silva", "4th"]], True), ("129", "129.0", [["Stewart", "129*"]], True),
             ("#2", "2.0", [["November 6", "#2"], ["November 13", "#2"], ["November 25", "#2"]], True),
             ("4", "4.0", [["Silva", "4th"]], False), ("4th", "4.0", [["Silva", "5th"]], False), ("129", "129.0", [["Stewart", "130*"]], False),
             ("4th", "4.0", [["Silva", "4th", 2008.0]], False), ("5", "5.0", [[12.0, "5*"]], False), ("5", "5.0", [[12.0, "5 (tie)"]], False)]
    for key, canon, rows, right in cases:
        assert bool(wtq_grader(key, canon)(rows)) == right, (key, rows)
        cells = [str(int(row[0]) if isinstance(row[0], float) and row[0].is_integer() else row[0]) for row in rows]
        alone = bool(published(cells, key, canon))     # the published evaluator alone, on each row's first cell
        assert right or not alone, (key, rows)         # whatever it takes alone, the grader takes
        if all(len(row) == 1 for row in rows):         # and of one column the two say the same
            assert alone == right, (key, rows)
    # a key's own text answers it: alone, before a name, before a number (keys of the training split, each kind)
    for key, canon in (("3rd", "3.0"), ("#10", "10.0"), ("29g", "29.0"), ("20.44 m", "20.44"), ("1,450 tonnes", "1450.0"), ("2 doz.", "2.0"),
                       ("£6,000,000", "£6,000,000"), ("40(2)", "40(2)"), ("24,000,000", "24,000,000"), ("Brazil", "Brazil"), ("7", "7.0")):
        for rows in ([[key]], [[key, "beside"]], [[key, 2008.0]]):
            assert wtq_grader(key, canon)(rows), (key, rows)
    # HiTab reads its keys by a number of its own: one that is text to it and a number to the sheet, before a name
    cut = hitab_grader(["1.115 (0.521"])
    assert cut([["1.115 (0.521"]]) and cut([["1.115 (0.521", "experienced"]]) and not cut([["1.091 (0.340", "experienced"]])
    assert hitab_grader([12.3])([["canada", 12.3]]) and not hitab_grader([12.3])([["canada", 12.4]])


def test_a_command_a_review_gives_finds_the_repository():
    """A review's README says how to count it again: ``python regress/sets/reviews/<date>/scripts/<name>.py``. Python
    puts the script's folder on the path and not the repository, so a script run that way names the repository's root
    itself before it first imports one of the repository's packages, as every review's scripts have. Two scripts of
    the review of 2026-12-26 did not: each command its README and its results entry gave stopped at "No module named
    'regress'" (or 'engine'). A command written with PYTHONPATH (a run in another commit's checkout, which must import
    that checkout's engine) says where the packages come from and is left as it is."""
    reviews = public.eval_sets.SETS / "reviews"
    root = public.eval_sets.REPO
    packages = {folder.name for folder in root.iterdir() if (folder / "__init__.py").exists()}
    commands = 0
    for readme in sorted(reviews.glob("*/README.md")):
        for line in readme.read_text(encoding="utf-8").splitlines():
            named = re.search(r"\bpython\b[^`|]*?(regress/sets/reviews/[\w-]+/scripts/\w+\.py)", line)
            if named is None or "PYTHONPATH" in line:
                continue
            commands += 1
            script = root / named.group(1)
            assert script.exists(), f"{readme.relative_to(root)} names {named.group(1)}, which is not there"
            tree = ast.parse(script.read_text(encoding="utf-8"))
            imports = [node.lineno for node in ast.walk(tree)
                       if (isinstance(node, ast.Import) and any(alias.name.split(".")[0] in packages for alias in node.names))
                       or (isinstance(node, ast.ImportFrom) and not node.level and (node.module or "").split(".")[0] in packages)]
            paths = [node.lineno for node in ast.walk(tree)
                     if isinstance(node, ast.Call) and ast.unparse(node.func) in ("sys.path.insert", "sys.path.append")]
            assert not imports or (paths and min(paths) < min(imports)), \
                f"{named.group(1)} imports the repository at line {min(imports)} and names its root nowhere before"
    assert commands, "no review's README gives a command of this form"


def test_a_review_script_puts_no_other_checkout_on_its_path():
    """A path written out in a review's script is one machine's. Four scripts of the review of 2026-12-08 put
    ``C:\\work\\prereasoner-data`` on their path: in a worktree they read that tree's records with the main checkout's
    loaders and graders, and on a clone they found no repository at all. A script names what it puts on ``sys.path``
    from where it stands, never as a written path."""
    reviews = public.eval_sets.SETS / "reviews"
    root = public.eval_sets.REPO
    scripts = sorted(reviews.glob("*/scripts/*.py"))
    assert scripts, "no review holds a script"
    for script in scripts:
        for node in ast.walk(ast.parse(script.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and ast.unparse(node.func) in ("sys.path.insert", "sys.path.append"):
                written = [argument.value for argument in node.args
                           if isinstance(argument, ast.Constant) and isinstance(argument.value, str)]
                assert not written, \
                    f"{script.relative_to(root).as_posix()} puts the written path {written[0]} on its path at line {node.lineno}"


TESTS = [test_a_committed_change_is_gated_as_an_uncommitted_one_is, test_two_processes_of_one_pid_keep_their_own_spend, test_a_kept_reference_names_what_it_was_kept_on_and_its_gate,
         test_a_change_that_wins_no_more_than_it_loses_elsewhere_is_not_kept, test_more_unmarked_wrong_answers_are_not_kept_even_with_more_wins, test_unmarked_wrong_answers_are_weighed_as_a_share_of_the_answered, test_an_error_is_no_answer_the_rate_can_weigh,
         test_a_level_change_is_kept_without_claiming_a_gain, test_an_accuracy_gain_needs_the_sign_test, test_a_set_not_read_whole_keeps_nothing,
         test_the_judge_half_is_counted_from_two_reads, test_a_judge_read_holding_a_served_error_is_not_judged,
         test_keeping_changed_engine_files_needs_their_gate_record, test_churn_is_not_kept,
         test_what_production_serves_is_reported, test_the_hash_covers_the_data_files_the_engine_loads,
         test_the_gate_stamp_tracks_the_runtime_copy_of_a_committed_head, test_a_resumed_frozen_read_reads_a_refused_workbook_again,
         test_a_run_is_stamped_as_it_begins_and_refused_if_the_engine_changes, test_a_model_alone_reads_each_question_on_its_own_payload,
         test_a_teacher_answers_each_closed_question_with_its_option_and_is_replayed,
         test_a_record_file_that_differs_from_its_manifest_is_never_judged,
         test_a_stamp_names_every_part_a_grade_depends_on, test_the_gate_refuses_two_sides_measured_otherwise,
         test_a_gate_says_whether_its_sides_read_numbers_alike,
         test_a_gate_record_is_counted_again_from_its_runs, test_a_change_to_a_grader_alone_is_kept_only_by_a_gate,
         test_the_gate_reports_the_answers_a_change_adds, test_the_gate_reports_the_right_answers_a_change_warns_of_or_retries,
         test_each_engine_judged_against_a_base_is_a_look,
         test_a_runs_stamp_is_kept_with_its_records, test_one_reader_says_which_cells_of_a_result_are_its_answer,
         test_the_graders_read_the_answer_through_the_one_reader, test_a_number_is_what_the_sheets_reader_reads,
         test_tied_lines_share_a_figure, test_a_published_grader_stays_the_measure,
         test_a_key_its_set_reads_otherwise_than_the_sheet_is_answered_as_it_is_written,
         test_a_command_a_review_gives_finds_the_repository, test_a_review_script_puts_no_other_checkout_on_its_path]




def main():
    failed = 0
    for test in TESTS:
        try:
            test()
        except Exception as exc:     # an error is a failure of its test, and the tests after it still run
            failed += 1
            print(f"FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"keep gate: {len(TESTS) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
