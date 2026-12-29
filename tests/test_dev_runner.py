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
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, mock_open, patch


def _offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise RuntimeError("offline test")


def _exercise(args, prior=(), sqlite=(3, 46, 1), items=None):
    """main() over two fake questions (``items``, where a test gives its own) with every outside effect faked: (exit
    status, rows of each reference written, printed output). Its SQLite reports ``sqlite``, production's version unless
    a test asks for another, so the suite does not depend on the host's (Python 3.11.0's Windows build carries 3.38.4,
    which the runner refuses)."""
    from regress import run_dev_decisions as dev
    from regress import run_public as public

    output = io.StringIO()
    saved = "\n".join(json.dumps(row) for row in prior)
    with contextlib.ExitStack() as stack:
        def mock(obj, name, **kwargs):
            return stack.enter_context(patch.object(obj, name, **kwargs))
        mock(dev, "items_of", return_value=items or [SimpleNamespace(id="a"), SimpleNamespace(id="b")])
        mock(dev, "reference", return_value={})
        mock(dev, "ServedEntry")
        mock(dev, "TableQuery")
        mock(dev.eval_sets, "CallStore")
        mock(dev.eval_sets, "use_vector_source", return_value=None)
        mock(dev.llm, "DECISIONS_TRANSPORT")
        mock(dev.llm, "QUERY_TRANSPORT")
        mock(dev.sqlite3, "sqlite_version_info", new=tuple(sqlite))
        mock(dev.sqlite3, "sqlite_version", new=".".join(map(str, sqlite)))
        mock(public, "check_gate", return_value={"engine_hash": "permitted", "measure": {}, "settings": {}})     # a measurement the gate permits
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


def test_missing_calls_and_errors_do_not_create_answers_or_losses() -> None:
    from regress import run_dev_decisions as dev

    good = {"id": "ok", "pick": 0, "listed_right": [True], "label": "right"}
    wrong = dict(good, listed_right=[False], label="wrong")
    missing = dict(good, id="absent", label="asked", miss="not recorded", pick=None)
    failed = dict(good, id="error", label="asked", error="VectorMiss", pick=None)
    asked = dict(good, id="asked", label="asked", pick=None, listed_right=[])
    rows = [wrong, missing, failed, asked]
    reference = {row["id"]: dict(good, id=row["id"]) for row in rows}
    counts = {"n": 0, "misses": 0, "errors": 0, "mismatches": 0,
              "labels": {}, "reference_labels": {}, "levels": {}}
    for row in rows:
        dev.compare(row, reference, "messy")
        dev.tally(counts, row)
    assert (counts["n"], counts["misses"], counts["errors"]) == (4, 1, 1)
    assert counts["labels"] == {"wrong": 1, "asked": 1}, counts
    assert counts["reference_labels"] == {"right": 2}
    assert counts["mismatches"] == 2
    result = dev.gate(rows, reference)
    assert (result["paired"], result["losses"], result["wins"]) == (2, 2, 0), result
    assert result["reference_built"] == 2 and result["unwarned_wrong"] == 1
    reverse = dev.gate(list(reference.values()), {r["id"]: r for r in rows})
    assert (reverse["paired"], reverse["losses"], reverse["wins"]) == (2, 0, 2), reverse
    assert dev.asked_again(rows) == [wrong, asked]
    pending = dict(missing, label=None)
    assert dev.known([pending], Path("record")) == [pending]
    assert dev.asked_again([pending]) == []
    print("  PASS  incomplete rows are neither labels nor wins or losses")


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
                           pool=[SimpleNamespace(evidence=(f"reading {at}",)) for at in range(len(rows))], **_listed(len(rows))), decision


def _listed(count: int) -> dict:
    """What a selection holds beside its rows: each listed candidate's program, the list it is, the lists asked, and how
    the answer stood once they had decided (nothing kept of it here)."""
    from engine.program.language import Col, Show
    return {"programs": tuple(Show("t0", (Col("t0", at),)) for at in range(count)), "listing": "stock", "decided": (), "stood": None, "alike": False}


def _as_read(selection, at):
    """A served run that gives the rows the choice read (the dev runner's served_answer, on a selection of no tables)."""
    return selection.answer(at), "same"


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

    with patch.object(dev, "served_answer", _as_read):
        _the_replay_grades_the_engines_own_pick(dev)


def _the_replay_grades_the_engines_own_pick(dev) -> None:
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
                            rows=(), answer=lambda at: (), pool=[], **_listed(0))
    nothing = dev.selection_row(_item(), empty)
    assert nothing["pick"] is None and nothing["listed_answer"] == [] and dev.pick_right(nothing) is False, nothing
    assert nothing["label"] == "asked"

    rows = ((("right",),), (("wrong",),))
    erred = SimpleNamespace(selected=None, erred=0, warned=False, sure=False, confidence=0.05, probabilities={"r00": 0.3, "r01": 0.3, "none": 0.4},
                            rows=rows, answer=lambda at: rows[at], pool=[SimpleNamespace(evidence=("reading 0",)), SimpleNamespace(evidence=("reading 1",))],
                            **_listed(2))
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


# ------------------------------------------------------------------------------------------ the stage map
def test_each_question_takes_its_first_losing_stage() -> None:
    """K5: each question at the first stage that loses it, in serving order, from what the run measured, and the stage
    of what the person holds by default. A right pick is right whatever its mark, and a wrong program by the edit pair;
    a listed right answer the pick is not is listed not picked unless the edit pair tells it from the gold; an unbuilt
    question is pruned where the deep decode finds a right program, else classed by the taught reading (the form
    question's own say, never another call's), else not built; without a deep decode it is unmeasured. These cases
    staged the own sets in run_public.py taught_stages before (moved here: one map)."""
    from regress import run_dev_decisions as dev

    searched = {"searched": True, "found": None, "depth": 500}
    assert dev.first_stage(True, [True]) == ("right", "")
    assert dev.first_stage(True, [True], identity={"pick": dev.SAME}) == ("right", dev.SAME)
    assert dev.first_stage(True, [True], identity={"pick": dev.DIFFERS})[0] == "wrong program"
    assert dev.first_stage(None, [])[0] == "unmeasured"
    assert dev.first_stage(False, [False, True])[0] == "listed not picked"
    assert dev.first_stage(False, [False, True], identity={"listed": {"1": dev.DIFFERS}}, deep=searched)[0] == "not built"
    assert dev.first_stage(False, [False, True], identity={"listed": {"1": dev.UNMOVED}}) == ("listed not picked", "rank 2")
    assert dev.first_stage(False, [False], doubt=True)[0] == "ambiguous gold"
    assert dev.first_stage(False, [False], recalc={"status": "recalculated", "right": True})[0] == "executed wrong"
    assert dev.first_stage(False, [False], deep={"searched": True, "found": "budget", "rank": 61})[0] == "pruned"
    assert dev.first_stage(False, [False], deep={"searched": True, "found": "deeper", "rank": 212}) == ("pruned", "deeper rank 212")
    assert dev.first_stage(False, [False])[0] == "unmeasured"
    assert dev.first_stage(False, [False], deep=searched) == ("not built", "absent at 500")
    assert dev.first_stage(False, [False], deep=searched, unbuilt=("language", "operation")) == ("language", "operation")

    reading = lambda lacking: {"questions": ["aggregate", "form", "measure"], "lacking": lacking, "note": lacking}
    taught = {"fd/C": {"engine": True, "listed_right": [True], "taught": [reading("nothing")]},
              "fd/D": {"engine": False, "listed_right": [False], "taught": [{"questions": ["c000"], "lacking": "sheet", "note": ""}, reading("offered")]},
              "fd/E": {"engine": False, "listed_right": [False], "taught": [reading("nothing")]},
              "fd/L": {"engine": False, "listed_right": [False], "taught": [reading("operation")]},
              "fd/X": {"kind": "error"}}
    with patch.object(dev, "taught_records", lambda run, name: taught):
        classes = {key: dev.taught_class("taught-run", "freshdev", key) for key in ("fd/C", "fd/D", "fd/E", "fd/L", "fd/X", "fd/F")}
        assert dev.taught_class(None, "freshdev", "fd/C") is None
    assert classes == {"fd/C": ("reading", "taught answer right"), "fd/D": ("reading", "shortlist"), "fd/E": ("builder", "nothing"),
                       "fd/L": ("language", "operation"), "fd/X": None, "fd/F": None}, classes

    right, wrong = ("right", ""), ("not built", "absent at 500")
    assert dev.default_stage(right, True, False) == ("retry lost", "")
    assert dev.default_stage(wrong, False, True) == ("right", "the retry's answer")
    assert dev.default_stage(wrong, False, False) == wrong and dev.default_stage(right, True, None) == right
    assert dev.retried_right(True, "failed") and not dev.retried_right(True, "unanswerable") and dev.retried_right(False, "right")
    print("  PASS  each question takes its first losing stage, first and default")


def test_the_observer_passes_the_served_path_through_and_keeps_the_answers_decode() -> None:
    """K5 measures no served module from inside: the observer wraps Decoder.decode and answer.verify while it holds,
    returns their results unchanged, keeps the answer's decode (the last at answer.DECODE_K before the run list, a
    deeper decode beside it passed over) and restores both on leaving. deep_search then finds a right program the
    budget never ran first, else the first deeper one not among the served 50, else none at its depth."""
    from engine.program import answer as answer_module
    from engine.program.decoder import Decoder
    from regress import run_dev_decisions as dev

    decoded = SimpleNamespace(programs=(SimpleNamespace(program="a"), SimpleNamespace(program="b")))
    with patch.object(Decoder, "decode", lambda self, reading, **options: decoded), \
            patch.object(answer_module, "verify", lambda programs, tables, expected=None, **options: ("ran a",)):
        stub = Decoder.decode
        with dev.Observed() as seen:
            assert Decoder.decode("decoder", "reading", k=answer_module.DECODE_K, weights="w") is decoded
            assert Decoder.decode("decoder", "another", k=150) is decoded
            assert answer_module.verify(decoded.programs, "tables", "expected", top=50) == ("ran a",)
        assert Decoder.decode is stub, "the observer left its wrapper in place"
    assert seen.answer[:3] == ("decoder", "reading", {"k": answer_module.DECODE_K, "weights": "w"}), seen.answer
    assert (seen.verified, seen.tables, seen.expected) == (("ran a",), "tables", "expected")

    deeper = SimpleNamespace(programs=[SimpleNamespace(program=name) for name in ("a", "c", "b", "d")])
    seen.answer = (SimpleNamespace(decode=lambda reading, **options: deeper), "reading", {"k": 50}, decoded.programs)
    with patch("engine.program.verifier.verify_one", lambda scored, tables, expected: scored.program):
        assert dev.deep_search(seen, lambda program: program == "b")["found"] == "budget"
        found = dev.deep_search(seen, lambda program: program == "d")
        assert (found["found"], found["rank"], found["depth"]) == ("deeper", 4, 4), found
        assert dev.deep_search(seen, lambda program: program == "z")["found"] is None
    seen.clear()
    assert dev.deep_search(seen, lambda program: True) == {"searched": False}
    print("  PASS  the observer passes the served path through and keeps the answer's decode")


def _minimal_xlsx(path: Path, cells: str) -> None:
    import zipfile
    with zipfile.ZipFile(path, "w") as book:
        book.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        book.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                      '<sheet name="Data" sheetId="1" r:id="rId1"/></sheets></workbook>')
        book.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                      '<Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        book.writestr("xl/worksheets/sheet1.xml", '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                      f'<sheetData><row r="2">{cells}</row></sheetData></worksheet>')


def test_an_edit_moves_plain_figures_only() -> None:
    """The edit pair's edits change a cell only where it holds a number: in an .xlsx a formula keeps its formula and its
    cached value moves (a printed total moves with its column), a text (shared string), a formula giving a text and an
    empty cell are their own, and a cell of another tab is never touched; in a .csv a figure written with a separator, a percent or a sign of currency is its own text. Each column
    moves by its own amount, between one and two parts in a hundred, its cells together, so the sums the sheet prints
    still hold."""
    import re
    import zipfile
    from regress import run_dev_decisions as dev

    with tempfile.TemporaryDirectory() as folder:
        source, target = Path(folder) / "in.xlsx", Path(folder) / "out.xlsx"
        _minimal_xlsx(source, '<c r="A2" t="s"><v>0</v></c><c r="B2"><v>10</v></c><c r="C2" t="n"><v>20</v></c>'
                              '<c r="D2"><f>B2+C2</f><v>30</v></c><c r="E2" s="1"/><c r="F2" t="str"><f>A2</f><v>x</v></c>')
        edits = {("Data", address): 99.5 for address in ("A2", "B2", "C2", "D2", "E2", "F2")} | {("Other", "B2"): 7.0}
        assert dev.edit_xlsx(source, target, edits) == 3
        sheet = zipfile.ZipFile(target).read("xl/worksheets/sheet1.xml").decode("utf-8")
        cells = dict(re.findall(r'<c r="([A-Z]+\d+)"[^>]*?(?:/>|>(.*?)</c>)', sheet))
        assert cells == {"A2": "<v>0</v>", "B2": "<v>99.5</v>", "C2": "<v>99.5</v>", "D2": "<f>B2+C2</f><v>99.5</v>", "E2": "",
                         "F2": "<f>A2</f><v>x</v>"}, cells
        plain, written = Path(folder) / "in.csv", Path(folder) / "out.csv"
        plain.write_text('Name,Count,Share,Money\nA,12,"1,234",5%\nB,-3.5,$4,7\n', encoding="utf-8")
        edits = {("in", address): 1.25 for address in ("B2", "C2", "D2", "B3", "C3", "D3", "A2")}
        assert dev.edit_csv(plain, written, edits) == 3
        assert written.read_text(encoding="utf-8").splitlines() == ["Name,Count,Share,Money", 'A,1.25,"1,234",5%', "B,1.25,$4,1.25"]
    amounts = {dev.moved_by("Data", dev.column_letters(f"{letters}{row}")) for letters in ("A", "B", "Z", "AA", "AB") for row in (2, 3, 40)}
    assert len(amounts) == 5 and all(0.01 <= amount < 0.02 for amount in amounts), amounts
    print("  PASS  an edit moves plain figures only, each column by its own amount")


def _sales_catalog(folder: Path):
    from regress import eval_sets
    (folder / "workbooks").mkdir()
    (folder / "workbooks" / "sales.csv").write_text("Region,Sales,Cost\nEast,10,25\nWest,30,15\nNorth,20,20\n", encoding="utf-8")
    return eval_sets._fresh_loader("workbooks/sales.csv", folder)()


def _gold(program: str, name: str, source: str | None = None):
    """A stand-in for fresh dev's sandboxed runner: the gold program "sum:<column>" or "count" over the csv given."""
    import csv
    with open(source, encoding="utf-8", newline="") as held:
        rows = list(csv.DictReader(held))
    if program == "count":
        return True, float(len(rows)), None
    return True, sum(float(row[program.split(":", 1)[1]]) for row in rows), None


def test_an_edit_pair_tells_a_right_number_from_a_wrong_program() -> None:
    """Program identity, not the answer's number, decides a right program on fresh dev (K5): the total of Sales and the
    total of Cost are both 60 on the sheet, and only the first is the gold program's; on the edited file the gold's
    total moves with the Sales cells, so the Cost total differs and the Sales total is the same. A count moves with no
    figure: unmoved, which tells nothing. The stage map then reads a right number from the Cost total as a wrong program."""
    from engine.program.execute import answered, run
    from engine.program.language import Agg, Col
    from engine.program.names import COUNT, SUM
    from engine.program.store import RequestTables
    from regress import run_dev_decisions as dev

    with tempfile.TemporaryDirectory() as folder:
        catalog = _sales_catalog(Path(folder))
        table = catalog.tables[0]
        position = {column.name: column.position for column in table.columns}
        sales, cost = (Agg(SUM, Col(table.id, position[name]), table.id) for name in ("Sales", "Cost"))
        count = Agg(COUNT, None, table.id)
        tables = RequestTables(catalog)
        rows = {program: answered(program, run(program, tables).rows, catalog) for program in (sales, cost, count)}
        assert {program: float(found[0][0]) for program, found in rows.items()} == {sales: 60.0, cost: 60.0, count: 3.0}, rows
        keys = {"fd/T1": ("number", 60.0), "fd/T2": ("number", 3.0)}
        with patch.object(dev, "fresh_file", lambda item: Path(folder) / item.book), patch.object(dev, "_fresh_keys", lambda: keys), \
                patch.object(dev, "_gold_runner", lambda: _gold):
            pair = dev.EditPair(SimpleNamespace(id="fd/T1", book="workbooks/sales.csv", program="sum:Sales", question="total sales"), catalog)
            verdicts = {name: pair.verdict(program, rows[program]) for name, program in (("sales", sales), ("cost", cost))}
            counted = dev.EditPair(SimpleNamespace(id="fd/T2", book="workbooks/sales.csv", program="count", question="how many regions"), catalog)
            verdicts["count"] = counted.verdict(count, rows[count])
    assert verdicts == {"sales": dev.SAME, "cost": dev.DIFFERS, "count": dev.UNMOVED}, verdicts
    assert dev.first_stage(True, [True], identity={"pick": verdicts["cost"]})[0] == "wrong program"
    print("  PASS  an edit pair tells a right number from a wrong program")


def test_an_edit_pair_tells_two_lines_of_one_column_apart() -> None:
    """The Accuracy review's case outside K5's own (2026-12-20, opt2logs/probes/an-review/pair_outside.py): the column
    edit moves a column as one, so the Sales of North and the Sales of South, 20 each, agreed on it and a first answer
    from South's line was read right where the gold program reads North's. The line edit moves each two neighbouring
    data lines of a column apart, one up and one down, so every printed sum holds (the printed All regions line is
    left as it is and still sums its lines), and the two lines part there: North's the gold's, South's another program."""
    import csv as reader
    from engine.program.execute import answered, run
    from engine.program.language import Agg, Col, Equals
    from engine.program.names import SUM
    from engine.program.store import RequestTables
    from regress import eval_sets
    from regress import run_dev_decisions as dev

    def gold(program, name, source=None):
        with open(source, encoding="utf-8", newline="") as held:
            rows = list(reader.DictReader(held))
        region = program.split(":", 1)[1]
        return True, sum(float(row["Sales"]) for row in rows if row["Region"] == region), None

    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        (folder / "workbooks").mkdir()
        (folder / "workbooks" / "sales.csv").write_text("Region,Sales,Cost\nEast,10,25\nWest,30,15\nNorth,20,20\nSouth,20,31\n"
                                                         "All regions,80,91\nCentral,45,12\n", encoding="utf-8")
        catalog = eval_sets._fresh_loader("workbooks/sales.csv", folder)()
        table = catalog.tables[0]
        assert table.is_data == [True, True, True, True, False, True], table.is_data
        moved = dev.moved_apart(catalog)
        assert set(moved) == {(table.tab, address) for address in ("B2", "B3", "B4", "B5", "C2", "C3", "C4", "C5")}, sorted(moved)
        for column in "BC":     # each pair sums as before, so the printed line, left alone, still sums its lines
            assert abs(sum(moved[(table.tab, f"{column}{row}")] for row in (2, 3, 4, 5)) - {"B": 80, "C": 91}[column]) < 1e-9
            assert all(moved[(table.tab, f"{column}{row}")] != moved[(table.tab, f"{column}{row + 1}")] for row in (2, 4))
        at = {column.name: column.position for column in table.columns}
        north, south = (Agg(SUM, Col(table.id, at["Sales"]), table.id, (Equals(Col(table.id, at["Region"]), region),)) for region in ("North", "South"))
        tables = RequestTables(catalog)
        rows = {program: answered(program, run(program, tables).rows, catalog) for program in (north, south)}
        assert float(rows[north][0][0]) == float(rows[south][0][0]) == 20.0
        with patch.object(dev, "fresh_file", lambda item: folder / item.book), patch.object(dev, "_fresh_keys", lambda: {"fd/T1": ("number", 20.0)}), \
                patch.object(dev, "_gold_runner", lambda: gold):
            pair = dev.EditPair(SimpleNamespace(id="fd/T1", book="workbooks/sales.csv", program="sales:North", question="sales of North"), catalog)
            verdicts = {"north": pair.verdict(north, rows[north]), "south": pair.verdict(south, rows[south])}
            assert pair.edits() == {"columns": "read", "lines": "read"}, pair.edits()
    assert verdicts == {"north": dev.SAME, "south": dev.DIFFERS}, verdicts
    assert dev.first_stage(True, [True], identity={"pick": verdicts["south"]})[0] == "wrong program"
    print("  PASS  an edit pair tells two lines of one column apart")


FAKE_OFFICE = r'''
import sys, openpyxl
from pathlib import Path
out, book = Path(sys.argv[sys.argv.index("--outdir") + 1]), Path(sys.argv[-1])
out.mkdir(parents=True, exist_ok=True)
held = openpyxl.load_workbook(book)
held["_recalc"]["A1"] = float(Path(book.parent / "value.txt").read_text()) if (book.parent / "value.txt").exists() else 60.0
held.save(out / book.name)
'''


def test_the_emitted_formula_is_recalculated_and_read_back() -> None:
    """The recalculation audit (K5): an answer's emitted formula goes on a new tab of its workbook, LibreOffice
    recalculates it, and its value is read back against the engine's answer and the key; an answer with no formula to
    paste, an answer that is no figure, and a machine without LibreOffice are said as such, never guessed. Here a stand-in
    for LibreOffice writes the value back: the converter's own run is measured where LibreOffice is installed."""
    try:
        import openpyxl  # noqa: F401
    except ImportError:
        print("  SKIP  test_the_emitted_formula_is_recalculated_and_read_back: openpyxl absent")
        return
    import tempfile as files
    from engine.program.execute import answered, run
    from engine.program.language import Agg, Col
    from engine.program.names import SUM
    from engine.program.store import RequestTables
    from regress import run_dev_decisions as dev

    with files.TemporaryDirectory() as folder:
        catalog = _sales_catalog(Path(folder))
        table = catalog.tables[0]
        sales = Agg(SUM, Col(table.id, next(column.position for column in table.columns if column.name == "Sales")), table.id)
        tables = RequestTables(catalog)
        rows = answered(sales, run(sales, tables).rows, catalog)
        office = Path(folder) / "office.py"
        office.write_text(FAKE_OFFICE, encoding="utf-8")
        item = SimpleNamespace(id="fd/T1", book="workbooks/sales.csv", question="total sales")
        with patch.object(dev, "fresh_file", lambda item: Path(folder) / item.book), patch.object(dev, "_fresh_keys", lambda: {"fd/T1": ("number", 60.0)}):
            found = dev.recalculated(item, sales, tables, rows, office=[sys.executable, str(office)])
            with patch.object(dev, "soffice", lambda: None):
                absent = dev.recalculated(item, sales, tables, rows)
        with patch.object(dev, "_fresh_keys", lambda: {"fd/T1": ("name", "x")}):
            named = dev.recalculated(item, sales, tables, rows)
    assert found["status"] == "recalculated" and found["agrees"] and found["right"] and found["formula"].startswith("="), found
    assert absent["status"] == "absent" and named["status"] == "not a figure", (absent, named)
    print("  PASS  the emitted formula is recalculated and read back")


def test_a_retry_is_counted_owed_and_offered_apart() -> None:
    """The retry's transitions (K5, R6): won, lost, right kept, wrong kept, over the retries the mark owed and over the
    Retries a likely-wrong answer offered and the person clicked, counted apart in the served summary, never summed; the
    public runner's records stage their default by the owed retry (a right first answer it replaced wrong: retry lost)."""
    from regress import run_dev_decisions as dev
    from regress import run_public as public

    assert dev.transitions([(False, True), (True, False), (True, True), (False, False), (False, True)]) == \
        {"won": 2, "lost": 1, "right kept": 1, "wrong kept": 1}
    row = lambda **fields: {"id": fields.pop("id"), "first": "answer", "route": "decisions", "level": None, "yes_no": False, "final": "answer",
                            "first_by_key": None, "final_by_key": None, **fields}
    rows = [row(id="a", first_right=False, final_right=True, retried=True),
            row(id="b", first_right=True, final_right=False, retried=True),
            row(id="c", first_right=False, final_right=False, retried=False, clicked="answer", clicked_right=True),
            row(id="d", first_right=True, final_right=True, retried=False, clicked="answer", clicked_right=False),
            row(id="e", first_right=True, final_right=True, retried=False)]
    counts = dev.served_summary(rows, {})
    assert counts["retry_owed"] == {"won": 1, "lost": 1, "right kept": 0, "wrong kept": 0}, counts["retry_owed"]
    assert counts["retry_offered"] == {"won": 1, "lost": 1, "right kept": 0, "wrong kept": 0}, counts["retry_offered"]
    lost = {"kind": "erred", "engine": True, "listed_right": [True], "retry": {"outcome": "wrong"}}
    kept = {"kind": "erred", "engine": False, "listed_right": [False], "retry": {"outcome": "right"}, "deep": {"searched": True, "found": None, "depth": 500}}
    assert public.row_stage(lost) == ("right", "retry lost") and public.row_stage(kept) == ("not built", "right")
    assert public.row_stage({"kind": "error", "listed_right": []}) == ("unmeasured", "unmeasured")
    print("  PASS  a retry is counted owed and offered apart")


def test_a_retry_does_to_an_answer_in_an_evaluator_what_it_does_in_serving() -> None:
    """One rule says what a retry does to the answer it was asked for (engine/retry.py Retried.becomes): its rows take the
    answer's place, its word that the sheet cannot answer does, and a query that found no value or did not run leaves it.
    The replay and the public runner graded the rows of a retry that found no value: a right first answer was counted
    replaced by a wrong one, where serving keeps it on the screen. Each kind of retry through serving, then through both
    runners' one grading, beside a first answer that is right and one that is wrong."""
    from engine import retry as module
    from engine.retry import LEAVES, STANDS_IN, WITHDRAWS, Retried
    from regress import run_dev_decisions as dev
    from tests.test_sql_ast import _choice, _decided, _hermetic_planner, _orders_request

    item = SimpleNamespace(id="q", question="total amount for East", grade=lambda rows: [list(row) for row in rows] == [[240.5]], alternate=None)
    column, planner = ("total amount",), _hermetic_planner()
    kinds = ((Retried(True, "SELECT 1", "Adds the East rows.", column, ((240.5,),)), STANDS_IN, "right", (True, True)),
             (Retried(True, "SELECT 1", "Adds every row.", column, ((671.0,),)), STANDS_IN, "wrong", (False, False)),
             (Retried(False, "", "The sheet has no column of costs."), WITHDRAWS, "unanswerable", (False, False)),
             (Retried(True, "SELECT 1", "Adds the Eest rows.", column, ((None,),)), LEAVES, "failed", (True, False)),
             (Retried(True, "SELECT 1", "Lists the Eest rows.", column, ()), LEAVES, "failed", (True, False)),
             (Retried(True, "SELECT x", "Adds x.", error="no such column: x"), LEAVES, "failed", (True, False)))
    first = {"result": {"columns": ["total amount"], "rows": [[671.0]]}, "check": {"state": "erred", "level": "very_likely_wrong"}}
    for retried, becomes, outcome, held in kinds:
        with patch.object(module, "retry", lambda *_args, said=retried, **_named: said):
            (served, kept), _calls = _decided(_choice(0.9), lambda: (planner.retry_answer(_orders_request(), item.question), planner.settled(first, _orders_request(), item.question)))
        assert retried.becomes == becomes and dev.retry_outcome(item, retried) == outcome, (retried, retried.becomes, dev.retry_outcome(item, retried))
        assert (kept is first) == (becomes == LEAVES), (retried, kept)
        assert (served["result"] is not None) == (becomes == STANDS_IN) and (served.get("clarify") is True) == (becomes == WITHDRAWS), served
        assert tuple(dev.retried_right(right, outcome) for right in (True, False)) == held, (retried, outcome)
    print("  PASS  a retry does to an answer in an evaluator what it does in serving")


def test_a_replay_refuses_a_sqlite_that_sums_otherwise_than_production() -> None:
    """SQLite before 3.43 adds SUM, TOTAL and AVG left to right: a checkout on Python 3.11.0's SQLite 3.38.4 missed 188
    of 206 messy, WTQ and fresh dev questions on 2026-12-21, the counts saying nothing of why. The replay refuses such a
    SQLite before it reads a question, naming both versions; on production's 3.46.1 it runs (contrast)."""
    status, written, output = _exercise([], sqlite=(3, 38, 4))
    assert isinstance(status, str) and "3.38.4" in status and "3.43.0" in status, f"a replay on SQLite 3.38.4 ran: {status!r}"
    assert written == [], "nothing is kept"
    status, written, output = _exercise([], sqlite=(3, 46, 1))
    assert not (isinstance(status, str) and "SQLite" in status), f"a replay on SQLite 3.46.1 was refused: {status!r}"


def test_a_databench_list_cell_is_written_from_its_plain_values() -> None:
    """A parquet list cell comes as a numpy array. numpy 2 writes a number of it by its repr, np.int64(270815203), where
    numpy 1.26.4, the locks' and the recordings', writes 270815203: a checkout on numpy 2 missed DataBench's 050_ING on
    2026-12-21. The loader writes a list cell from its plain values, alike under both."""
    import numpy as np
    from regress import eval_sets

    class Typed:            # a number whose repr names its type, as numpy 2's scalars' do
        def __init__(self, value):
            self.value = value

        def __repr__(self):
            return f"np.int64({self.value})"

        def item(self):
            return self.value

    class Cell:             # a list cell as pyarrow hands it over: item() refuses more than one element
        def __init__(self, values):
            self.values = values

        def item(self):
            raise ValueError("can only convert an array of size 1 to a Python scalar")

        def __iter__(self):
            return iter([Typed(value) for value in self.values])

        def tolist(self):
            return list(self.values)

    assert eval_sets._databench_cell(Cell([270815203, 340114249])) == "[270815203, 340114249]", \
        eval_sets._databench_cell(Cell([270815203, 340114249]))
    cells = {"[270815203, 340114249]": np.array([270815203, 340114249], dtype="int64"),
             "[7, 255]": np.array([7, 255], dtype="uint8"),
             "[0.1, nan, 1e+16, -0.0]": np.array([0.1, float("nan"), 1e16, -0.0]),
             "['a', None, \"it's\"]": np.array(["a", None, "it's"], dtype=object),
             "[]": np.array([], dtype="int64")}
    for text, cell in cells.items():
        assert eval_sets._databench_cell(cell) == text, (eval_sets._databench_cell(cell), text)
        assert eval_sets._databench_cell(cell) == str(list(cell)), "as numpy 1.26.4 wrote it"
    assert eval_sets._databench_cell(np.array([42], dtype="uint32")) == 42, "one element is read as the element (contrast)"


def test_a_databench_missing_date_is_a_blank_cell() -> None:
    """A missing date is a blank cell, as a sheet sends it: pandas hands a missing timestamp over as NaT, which is no
    Timestamp, and the loader wrote it as the text "NaT" (London's 18,693 missing last reviews were one value the
    engine grouped and counted: the generated sweep, 2026-12-24). Contrast: a date is written as it was; a missing
    number and a missing text stay blank. Negative: the text "NaT" in a cell is a text, as written."""
    try:
        import pandas as pd
    except ImportError:
        print("  SKIP  test_a_databench_missing_date_is_a_blank_cell: pandas absent (the evaluation installs it, the engine image does not)")
        return
    from regress import eval_sets

    frame = pd.DataFrame({"when": pd.to_datetime(["2019-05-01", None], utc=True), "n": [1.5, None], "t": ["a", None]})
    rows = [[eval_sets._databench_cell(value) for value in record] for record in frame.itertuples(index=False, name=None)]
    assert rows[1] == [None, None, None], rows
    assert rows[0] == ["2019-05-01 00:00:00+00:00", 1.5, "a"], rows
    assert eval_sets._databench_cell(pd.NaT) is None
    assert eval_sets._databench_cell("NaT") == "NaT", "a text is written as it stands"


def test_the_pick_is_graded_as_a_served_request_gives_it() -> None:
    """The review of 2026-12-25 (class 1a): the candidates run on SQLite's floats and the served program in exact
    decimals, and the choice, the mark and every evaluator read the candidate's rows. Teams whose costs are 0.1 + 0.2
    and 0.3: "how many teams' total cost is above 0.3" counted 3 on floats (0.30000000000000004 is above 0.3) and 2 as
    served. The candidates add in exact decimals too, and count 2. The replay runs the pick as serving
    runs it (served_answer): another answer than the choice read is graded as the person gets it and is a mismatch; a
    float's last digits apart is the answer the choice read."""
    from engine.program.catalog import Catalog
    from engine.program.execute import answered, run
    from engine.program.language import Agg, Col, Groups
    from engine.program.names import GT, SUM
    from engine.program.store import RequestTables
    from engine.sheet import compile_workbook, workbook_from_json
    from regress import run_dev_decisions as dev

    rows = [["Team", "Cost"], ["A", 0.1], ["A", 0.2], ["B", 0.3], ["C", 1.1], ["C", 2.2], ["D", 3.3]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Costs", "rows": rows}]})))
    table, tables = catalog.tables[0], RequestTables(catalog)
    team, cost = Col(table.id, 0), Col(table.id, 1)
    programs = (Groups(table.id, team, SUM, measure=cost, op=GT, number=0.3), Agg(SUM, cost, table.id), Agg("count", None, table.id))
    listed = tuple(run(program, tables).rows for program in programs)
    selection = SimpleNamespace(programs=programs, tables=tables, catalog=catalog, answer=lambda at: answered(programs[at], listed[at], catalog))
    assert dev.served_answer(selection, 0) == (((2,),), "same"), "a candidate adds as the served program does"
    listed = (((3,),), *listed[1:])     # what a run on floats gives
    served, stands = dev.served_answer(selection, 0)
    assert selection.answer(0) == ((3,),) and [tuple(map(str, row)) for row in served] == [("2",)] and stands == dev.DIFFERS, (selection.answer(0), served, stands)
    assert dev.served_answer(selection, 1)[1] in ("same", "close") and dev.served_answer(selection, 2) == (((6,),), "same")
    item = SimpleNamespace(id="q", grade=lambda result: [tuple(map(str, row)) for row in result] == [("2",)], alternate=None)
    shown = SimpleNamespace(selected=0, erred=None, warned=False, sure=False, confidence=0.9, probabilities={"r00": 0.9, "none": 0.1}, rows=listed,
                            pool=[SimpleNamespace(evidence=(f"reading {at}",)) for at in range(3)], listing="stock", decided=(), stood=None, alike=False, **vars(selection))
    row = {"id": "q", "miss": None, "error": None, **dev.selection_row(item, shown)}
    assert row["as_served"] == dev.DIFFERS and row["listed_right"][0] is False and row["served_right"] is True and row["label"] == "right" and dev.pick_right(row), row
    dev.compare(row, {"q": dict(row)}, "messy")
    assert any("served rows" in what for what in row["differs"]), row["differs"]


def test_a_demo_pick_is_run_as_served_on_its_open_request_database() -> None:
    """Each demo question's selection lives on its own request database (DemoRequests.select: the snapshot production
    built for its dataset), and the replay runs the pick as serving runs it once the selection is made (served_answer).
    The database closed as select returned, so every demo answer's served rows went unread ("error: ProgrammingError:
    Cannot operate on a closed database": 91 of 91 demo questions a mismatch on 2aba8379, 2026-12-26) and no demo
    reference could be kept. It stays open on the caller's stack until the caller ends the question's request."""
    import sqlite3

    import engine.program.answer as answer
    from engine import prepared
    from engine.program.catalog import Catalog
    from engine.program.execute import answered, run
    from engine.program.language import Agg
    from engine.sheet import compile_workbook, workbook_from_json
    from regress import run_dev_decisions as dev

    rows = [["Team", "Cost"], ["A", 0.5], ["B", 1.5]]
    catalog = Catalog.from_model(compile_workbook(workbook_from_json({"name": "book", "tabs": [{"name": "Costs", "rows": rows}]})))
    programs = (Agg("count", None, catalog.tables[0].id),)

    def select_query(question, tables):     # the one selection's result, its tables on the request's database as the engine holds them
        held = prepared.current_database().program_tables("book", catalog)
        listed = tuple(run(program, held).rows for program in programs)
        return SimpleNamespace(programs=programs, tables=held, catalog=catalog, answer=lambda at: answered(programs[at], listed[at], catalog))

    image = sqlite3.connect(":memory:")
    image.execute('CREATE TABLE "held" ("one" INTEGER)')
    with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as request, \
            patch.object(dev, "TableQuery", return_value=SimpleNamespace(select_query=select_query)), \
            patch.object(answer, "convert_target", answer.convert_target):     # DemoRequests records the convert question's currency through it
        maps = Path(folder)
        (maps / "costs.csv").write_bytes(b"Team,Cost\nA,0.5\nB,1.5\n")
        (maps / "book.json").write_bytes(b"{}")
        (maps / "book.main.sqlite").write_bytes(image.serialize())
        (maps / "book.kb.sqlite").write_bytes(image.serialize())
        demo = dev.DemoRequests(maps)
        selection = demo.select(SimpleNamespace(book="book", folder=maps, question="how many teams"), request)
        assert dev.served_answer(selection, 0) == (((2,),), "same"), dev.served_answer(selection, 0)
        request.close()
        assert prepared.current_database() is None     # the question's request ends where the caller ends it


def test_a_run_that_adds_unmarked_answers_is_kept_only_under_a_formula_fitted_on_it() -> None:
    """Of the 24 dev answers the engine came to give unmarked between 2026-12-20 and 2026-12-25, six were wrong, under
    a formula fitted before any of them. A run that gives answers unmarked that its reference did not is kept only
    when the formula in place was fitted on that run's decisions, named by their hash (decisions_hash): which does not
    move with the formula's own marks, and moves with a decision's facts or grade."""
    from regress import run_dev_decisions as dev

    def record(key, level, right=True, mark=0.9, mass=2.0):
        return {"id": key, "level": level, "mark": mark, "pick": 0, "listed_right": [right], "miss": None, "error": None,
                "decided": [{"list": "stock", "right": right, "alike": False, "differs": False, "unstated": False, "over": [],
                             "mark": mark, "kind": "answered", "facts": {"mass": mass}}]}

    held = {"a": record("a", "likely_correct"), "b": record("b", "likely_wrong")}
    same = [record("a", "likely_correct"), record("b", "likely_wrong")]
    added = [record("a", "likely_correct"), record("b", "likely_correct", right=False)]
    before = {"messy": None}     # a formula fitted on the set before its provenance named the decisions (2026-12-25)
    assert dev.refit_owed("messy", same, held, before) is None, "a run that adds no unmarked answer owes no refit"
    owed = dev.refit_owed("messy", added, held, before)
    assert owed and "1 answers unmarked" in owed and "1 of them wrong" in owed and "training.marks.fit" in owed, owed
    assert dev.refit_owed("messy", added, held, {"messy": dev.decisions_hash(added)}) is None
    assert dev.refit_owed("messy", added, held, {"messy": dev.decisions_hash(same)}) and dev.refit_owed("demo", added, held, before) is None
    remarked = [record("a", "very_likely_correct", mark=0.99), record("b", "likely_correct", right=False, mark=0.8)]
    assert dev.decisions_hash(remarked) == dev.decisions_hash(added), "the hash moved with the formula's marks"
    assert dev.decisions_hash([record("a", "likely_correct", mass=2.5), added[1]]) != dev.decisions_hash(added)
    assert dev.decisions_hash([record("a", "likely_correct", right=False), added[1]]) != dev.decisions_hash(added)
    counts = dev.gate(added, held)
    assert counts["added"] == [1, 1] and counts["unwarned_wrong"] == 0, counts     # label "wrong" is what the tally counts; the pair counts the added answer


def test_a_record_keeps_how_its_answer_stood_once_its_lists_had_decided() -> None:
    """An answer's level is of its mark once its lists have decided (engine/program/answer.py Stood): set against the
    other layouts' answers and its own lists' other choices, and marked by whether the sheet holds what is asked. The
    record kept the lists' decisions alone, so the mark's fit could not tell what was served: of the 2,582 answers it
    was fitted on, 124 were served at another level or from another list than their lists gave (2026-12-29). The record
    keeps what the mark read there as marks and probabilities alone (stood_row). Contrast: an answer that kept nothing
    of it has none, and the hash that names the decisions a formula was fitted on does not move with it."""
    from engine.program.answer import Instead, Stood
    from regress import run_dev_decisions as dev

    selection, _decision = _selection({"r00": 0.9, "r01": 0.1}, (1.0, 1.0))
    rival = lambda mark: Instead(mark, None, "another reading", ((7,),), "7")     # noqa: E731
    stood = Stood(0.93, (rival(0.6),), (rival(0.8), rival(0.4)), (("thing", 0.7), ("whose", 0.0), ("when", 0.1)), "by item")
    with patch.object(dev, "served_answer", _as_read):
        row = dev.selection_row(_item(), SimpleNamespace(**{**vars(selection), "stood": stood, "alike": True}))
        bare = dev.selection_row(_item(), selection)
    assert row["stood"] == {"alone": 0.93, "against": [0.6], "instead": [0.8, 0.4], "missing": {"thing": 0.7, "whose": 0.0, "when": 0.1},
                            "laid": "by item", "alike": True}, row["stood"]
    assert json.loads(json.dumps(row["stood"])) == row["stood"] and bare["stood"] is None and "stood" in dev.KEPT
    assert dev.decisions_hash([{**row, "id": "q"}]) == dev.decisions_hash([{**bare, "id": "q"}]), "the hash moved with how the answer stood"


def test_a_set_the_mark_formula_is_not_fitted_on_owes_no_refit() -> None:
    """The mark formula is fitted on the sets its provenance names (training/marks/fit.py ``sets``: the four dev sets),
    and the tabs set joined the replay on 2026-12-25: the formula's ``fitted_on`` never names it, so a tabs run that
    came to give one answer unmarked owed a refit no fit could pay, and its reference could never be kept again. The
    rule holds for the sets the formula in place names (fitted_on) and for no other. A set of a formula fitted before
    its provenance named its decisions (2026-12-25) is named with no hash, and owes its refit."""
    from engine.program import mark
    from regress import run_dev_decisions as dev

    def record(key, level, right=True):
        return {"id": key, "level": level, "mark": 0.9, "pick": 0, "listed_right": [right], "miss": None, "error": None,
                "decided": [{"list": "stock", "right": right, "alike": False, "differs": False, "unstated": False, "over": [],
                             "mark": 0.9, "kind": "answered", "facts": {"mass": 2.0}}]}

    held = {"a": record("a", "likely_correct"), "b": record("b", "likely_wrong")}
    added = [record("a", "likely_correct"), record("b", "likely_correct", right=False)]
    place = mark.MARK
    with tempfile.TemporaryDirectory() as folder:
        try:
            mark.MARK = Path(folder) / "mark.json"
            mark.MARK.write_text(json.dumps({"provenance": {"sets": ["messy", "wtq"], "fitted_on": {"wtq": dev.decisions_hash(added)}}}),
                                 encoding="utf-8")
            fitted = dev.fitted_on()
        finally:
            mark.MARK = place
    for name in ("tabs", "demo"):
        assert dev.refit_owed(name, added, held, fitted) is None, f"{name}: no fit reads it, and it owes a refit"
    assert fitted == {"messy": None, "wtq": dev.decisions_hash(added)}, fitted
    assert dev.refit_owed("messy", added, held, fitted), "a set the formula names with no hash owes its refit"
    assert dev.refit_owed("wtq", added, held, fitted) is None
    # the formula in place names the sets it was fitted on, each a set of the replay or one read to find faults: a keep
    # is asked only of the replay's, so a find set owes none
    from regress.run_public import FIND
    in_place = dev.fitted_on()
    assert set(in_place) & set(dev.SETS) and set(in_place) <= {*dev.SETS, *FIND} and not set(FIND) & set(dev.SETS), in_place


def test_the_marks_sample_is_read_whole_from_its_own_folder_and_refuses_another_file() -> None:
    """The mark's sample (regress/sets/fresh_mark, 2026-12-28) is answered by the dev replay under the name freshmark,
    its workbooks whole as fresh dev's are, so that the mark can be read, and a formula fitted, on answers no rule was
    written from. Its loader reads the questions its manifest was built for, on the workbooks the manifest pins: a
    questions file or a workbook changed after the build is refused, since a key was computed on that very file.
    Contrast: fresh dev's questions are not the sample's, and an id of the sample is looked for in the sample's folder
    alone."""
    import hashlib

    from regress import eval_sets
    from regress import run_dev_decisions as dev

    def digest(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "workbooks").mkdir()
        book = root / "workbooks" / "fm_made_up.csv"
        book.write_bytes(b"Ward,Beds\nNorth,12\nSouth,30\n")
        questions = root / "questions.jsonl"
        row = {"id": "FM-0001", "question": "How many beds are there in all?", "workbook_file": "workbooks/fm_made_up.csv", "sheet": "",
               "domain": "health", "kind": "sum", "answer_type": "number", "gold": 42}
        questions.write_bytes((json.dumps(row) + "\n").encode("utf-8"))

        def manifest() -> None:
            (root / "manifest.json").write_text(json.dumps({
                "questions_file": {"path": "questions.jsonl", "sha256": digest(questions)},
                "sources": [{"file": "workbooks/fm_made_up.csv", "sha256": digest(book)}]}), encoding="utf-8")

        manifest()
        with patch.object(eval_sets, "FRESH_MARK", root), patch.dict(eval_sets.FRESH_ROOTS, {"fm": root}):
            eval_sets._fresh_tabs.cache_clear()
            items = dev.items_of("freshmark", None)
            assert [item.id for item in items] == ["fm/FM-0001"] and dev.UPLOADS["freshmark"] == "file"
            assert eval_sets.fresh_file(items[0]) == book and items[0].grade([[42]]) and not items[0].grade([[41]])
            assert {item.id for item in eval_sets.fresh_dev()}.isdisjoint(item.id for item in items)
            questions.write_bytes((json.dumps({**row, "gold": 41}) + "\n").encode("utf-8"))
            for restore in (lambda: questions.write_bytes((json.dumps(row) + "\n").encode("utf-8")), manifest):
                try:
                    eval_sets.fresh_mark()
                except RuntimeError as refused:
                    assert "manifest" in str(refused)
                else:
                    raise AssertionError("a file its manifest does not pin was read")
                restore()
                if restore is not manifest:
                    book.write_bytes(b"Ward,Beds\nNorth,12\nSouth,31\n")     # the workbook, changed after the build
            assert [item.id for item in eval_sets.fresh_mark()] == ["fm/FM-0001"]
        eval_sets._fresh_tabs.cache_clear()


def test_the_marks_sample_is_held_to_no_reference_and_its_run_names_no_question() -> None:
    """The mark's sample is walled: a change is never held to its answers there, so no difference on it has to be
    explained and nothing leads anyone to its questions. Its run compares with no reference, prints counts alone (a
    miss is counted, never named), says whether it is whole and never "parity", and refuses what would keep it as a
    reference or pick a question out: --keep, --ids, --stages, --served. It is answered only when named: the default
    run is the parity sets'. Contrast: the same run of a parity set with no reference names each question as a
    mismatch, and names its miss."""
    from regress import run_dev_decisions as dev

    assert "freshmark" in dev.WALLED and "freshmark" not in dev.SETS
    measured = {"kind": "decided", "label": "right", "listed_answer": [[1]], "choose_p": [1.0], "pick": 0, "listed_right": [True],
                "level": "likely_correct", "mark": 0.9, "list": "stock"}
    row = {"id": "fm/FM-0001", "miss": None, "error": None, **measured}
    dev.compare(row, {}, "freshmark")
    assert row["differs"] == [] and "reference_label" not in row
    dev.compare(row, {}, "freshdev")
    assert row["differs"] == ["no reference outcome"]

    def run(sets: str, **faked):
        with contextlib.ExitStack() as stack:
            for name, value in {"workbook_key": {"return_value": "book"}, "tables_of": {"return_value": {}}, "scratch_database": {},
                                "in_view": {"return_value": None}, "selection_row": {"side_effect": lambda item, selection: dict(measured)},
                                **faked}.items():
                stack.enter_context(patch.object(dev, name, **value))
            return _exercise(["--sets", sets], items=[SimpleNamespace(id="a", question="one"), SimpleNamespace(id="b", question="two")])

    status, writes, output = run("freshmark")
    assert status == 0 and not writes, output[-400:]
    assert "MISMATCH" not in output and '"mismatches": 0' in output and '"right": 2' in output, output[-400:]
    assert output.splitlines()[-1] == "answered whole (held to no reference)" and "parity" not in output, output[-200:]
    status, _writes, output = run("freshdev")
    assert status == 1 and "MISMATCH freshdev a: no reference outcome" in output and output.splitlines()[-1] == "NOT at parity", output[-400:]

    missed = {"in_view": {"side_effect": dev.ReplayMiss("0123abcd")}}
    status, _writes, output = run("freshmark", **missed)
    assert status == 1 and '"misses": 2' in output and "MISS " not in output and "0123abcd" not in output, output[-400:]
    assert output.splitlines()[-1] == "NOT whole", output[-200:]
    status, _writes, output = run("freshdev", **missed)
    assert "MISS freshdev a: 0123abcd" in output, output[-400:]

    for option in (["--keep"], ["--stages"], ["--served"], ["--ids", "a"]):
        status, writes, output = _exercise(["--sets", "freshmark", *option])
        assert isinstance(status, str) and "held to no reference" in status and not writes and not output, (option, status, output[-200:])
    status, _writes, _output = _exercise(["--sets", "messy,freshmark", "--keep"])
    assert isinstance(status, str) and "freshmark is read for its counts alone" in status, status
    print("  PASS  the mark's sample is held to no reference: its run counts, names no question, and is never kept")


TESTS = [
    test_the_marks_sample_is_read_whole_from_its_own_folder_and_refuses_another_file,
    test_the_marks_sample_is_held_to_no_reference_and_its_run_names_no_question,
    test_the_pick_is_graded_as_a_served_request_gives_it, test_a_demo_pick_is_run_as_served_on_its_open_request_database,
    test_a_run_that_adds_unmarked_answers_is_kept_only_under_a_formula_fitted_on_it,
    test_a_record_keeps_how_its_answer_stood_once_its_lists_had_decided,
    test_a_set_the_mark_formula_is_not_fitted_on_owes_no_refit,
    test_keep_refuses_a_selection_of_the_set,
    test_a_set_of_no_question_is_no_reference,
    test_resume_asks_a_saved_miss_and_error_again_and_totals_every_row,
    test_missing_calls_and_errors_do_not_create_answers_or_losses,
    test_a_replay_without_record_never_calls_the_retry_model,
    test_a_resumed_row_is_compared_with_this_runs_reference,
    test_a_resume_refuses_a_label_it_never_writes,
    test_a_runs_references_are_one_generation,
    test_the_replay_grades_the_engines_own_pick,
    test_each_question_takes_its_first_losing_stage,
    test_the_observer_passes_the_served_path_through_and_keeps_the_answers_decode,
    test_an_edit_moves_plain_figures_only,
    test_an_edit_pair_tells_a_right_number_from_a_wrong_program,
    test_an_edit_pair_tells_two_lines_of_one_column_apart,
    test_the_emitted_formula_is_recalculated_and_read_back,
    test_a_retry_is_counted_owed_and_offered_apart,
    test_a_retry_does_to_an_answer_in_an_evaluator_what_it_does_in_serving,
    test_a_replay_refuses_a_sqlite_that_sums_otherwise_than_production,
    test_a_databench_list_cell_is_written_from_its_plain_values,
    test_a_databench_missing_date_is_a_blank_cell,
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
