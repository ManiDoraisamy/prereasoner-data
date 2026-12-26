"""The evaluation's Sheets sidebar read (regress/upload_sheets.js sidebar: the dev replay's, the frozen reads' and the
models' columns' --upload sidebar) is the add-on's own: sheets-addon/Code.js's plan of the visible tabs that hold rows
and its read of a tab past the worksheet limits, then the importer with the sidebar's leaveOut. It used to send the
tabs to the importer without leaveOut, so one tab past a limit refused the whole workbook where the add-on leaves that
tab out and sends the others; the never-read read of 2026-12-09 counted 80 such refusals as errors (2026-12-10). A
frozen read's count of its errors by kind (regress/run_frozen.py) is tested here beside the read."""
import json
import tempfile
import types
from pathlib import Path

import regress.run_dev_decisions as dev
from engine.request_validation import MAX_REQUEST_BYTES, MAX_UPLOAD_CELLS

WIDE = 1_010   # past the worksheet limit of 1,000 columns (web/public/lib/upload-limits.js, sheets-addon/Code.js GRID_LIMITS)


def _grid(name, rows, hidden=False):
    width = max(len(row) for row in rows)
    return {"name": name, "rows": rows, "columnFormats": [{"f": "General"} for _ in range(width)], "errorCells": [], "merges": [],
            "date1904": False, "hidden": hidden}


def _read(tabs, in_view):
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "tabs.json"
        source.write_text(json.dumps({"tabs": tabs, "inView": in_view}), encoding="utf-8")
        return [(name, text) for name, text, _record in dev._imported.__wrapped__("sidebar", str(source))]


DATA = _grid("Data", [["region", "amount"], ["north", 10], ["south", 20]])
WIDE_TAB = _grid("Wide", [[f"c{i}" for i in range(WIDE)], list(range(WIDE))])


def test_a_tab_past_a_limit_is_left_out_and_the_others_are_read():
    assert [name for name, _ in _read([DATA, WIDE_TAB], "Data")] == ["Data"]
    assert [name for name, _ in _read([WIDE_TAB, DATA], "Wide")] == ["Data"], "the tab in view too, when it is the one past the limit"


def test_a_tab_past_a_limit_only_by_one_far_cell_is_read_trimmed_to_its_filled_columns():
    far = [["region", "amount"] + [""] * (WIDE - 3) + ["note"], ["north", 10] + [""] * (WIDE - 3) + ["x"], ["south", 20] + [""] * (WIDE - 2)]
    (name, text), = _read([_grid("Sparse", far)], "Sparse")
    assert name == "Sparse" and text.splitlines()[0].count(",") == 2, text.splitlines()[0]


def test_a_workbook_none_of_whose_tabs_is_read_is_refused_as_the_sidebar_says_it():
    try:
        _read([WIDE_TAB], "Wide")
    except dev.UploadRefused as error:
        assert str(error).startswith("Not read: “Wide” (it has more than 1,000 columns)"), str(error)
    else:
        raise AssertionError("a workbook of one tab past the limits is refused")


def test_a_hidden_tab_is_not_read():
    assert [name for name, _ in _read([DATA, _grid("Secret", [["key"], ["x"]], hidden=True)], "Data")] == ["Data"]


def test_a_csv_file_past_the_engines_limits_is_refused_as_the_engine_refuses_it():
    """A client sends a CSV file as its text, which no importer checks, so the engine's own limits are the ones a person
    meets (engine/server.py: validate_tables, then _sheet_readings on each CSV before a row is built). The evaluation sent
    that text to the served entry unchecked: fresh dev's Seattle bicycle counter (122,675 rows), New York's maternity
    file (61,725) and the CDC's excess deaths (56,700 rows, 8.5 million characters) were answered, 14 questions a person
    uploading them was refused on (2026-12-10), and since 2026-12-16 is not: a tab's rows and a table's characters are
    bounded by the workbook's cells and the request's characters alone, the request's body since 2026-12-17 (30 MiB,
    MAX_REQUEST_BYTES). The refusal names the limit, the table's name quoted, so a frozen read keeps the kind without
    the sheet's words."""
    import regress.run_frozen as frozen

    def uploaded(text, how):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Bridge counts.csv"
            path.write_text(text, encoding="utf-8")
            held, dev.eval_sets.fresh_file = dev.eval_sets.fresh_file, lambda item: path
            try:
                return dev.uploaded_tables(types.SimpleNamespace(id="fd/FD-9999", book="b", tab=""), {}, how)
            finally:
                dev.eval_sets.fresh_file = held

    within = "day,count\n" + "".join(f"d{i},{i}\n" for i in range(122_675))
    lines = lambda count: "note\n" + ("x" * 99 + "\n") * count       # 100 characters a line
    for how in ("file", "sidebar"):
        assert [table["name"] for table in uploaded(within, how)] == ["bridge_counts"]
        assert [table["name"] for table in uploaded(lines(80_001), how)] == ["bridge_counts"]     # 8,000,105 characters
    more = MAX_UPLOAD_CELLS // 2 - 122_675 + 1       # one line past the cells, of two columns (377,326 while they are 1,000,000)
    past = [(within + "".join(f"e{i},{i}\n" for i in range(more)), f"has too many cells; maximum is {MAX_UPLOAD_CELLS}"),
            (",".join(f"c{i}" for i in range(WIDE)) + "\n" + ",".join("1" for _ in range(WIDE)) + "\n", "has too many columns; maximum is 1000"),
            (lines(MAX_REQUEST_BYTES // 100 + 1), "uploaded tables are too large")]     # 31,457,305 characters
    for how in ("file", "sidebar"):
        for text, said in past:
            try:
                uploaded(text, how)
            except dev.UploadRefused as error:
                assert said in str(error) and "bridge" not in frozen.error_class(error), (str(error), frozen.error_class(error))
            else:
                raise AssertionError(f"the engine refuses it ({how}): {said}")


def test_a_public_set_refuses_the_books_the_engine_refuses():
    """The public benchmark's sets counted a book within the upload limit by its rows, columns and cells alone, and
    missed the 8,000,000 characters a table could hold until 2026-12-16: DataBench test's TripAdvisor reviews (20,000
    rows, 29 questions) were scored within the limit, and the DataBench gate set's 10 refused books (106 of its 368
    questions) were answered (2026-12-10). A set's refused books are now the engine's own refusal of each book's table
    sent as its CSV text (regress/run_public.py refused_books): a book past the request's characters (its body's 30
    MiB since 2026-12-17, MAX_REQUEST_BYTES) is refused, one of 23 million (TripAdvisor's size) is not."""
    import regress.run_public as public

    class Book:
        def __init__(self, book, rows):
            self.id, self.book, self.rows = f"db/{book}/0", book, rows

        def load(self):
            raise dev._Payload({"tabs": [{"name": self.book, "rows": self.rows}]})

    reviews = Book("reviews", [["id", "review"]] + [[i, "word " * 200] for i in range(23_000)])    # 23 million characters
    longer = Book("longer", [["id", "review"]] + [[i, "word " * 200] for i in range(MAX_REQUEST_BYTES // 1_000 + 1)])  # 31.5 million
    small = Book("small", [["id", "amount"]] + [[i, i * 2] for i in range(10)])
    assert public.refused_books([small, reviews, longer, reviews]) == {"longer": "uploaded tables are too large"}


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
    assert [row["id"] for row in dev.asked_again(rows)] == ["a"]


def test_a_resumed_served_read_asks_every_failed_question_again_and_keeps_only_a_whole_set():
    """Fresh dev's E3 (2026-12-15): 12 questions whose request the database refused ("remaining connection slots are
    reserved", its 50 slots shared with production) were recorded as wrong answers, and --resume took every recorded id
    as done, so the set could never be made whole; a refusal by the upload limits was an "error" beside them. Now: a
    refused upload is the product's answer (refused) and is kept; a question the engine never answered (its request
    raised, or was served an error with no mark) is asked again on --resume, the last row of a question the one that
    counts, and the file as it was kept beside; an answer with no rows (marked: the engine's) and a retry that failed
    after an answer (what the person was served; the retry is not repeatable) are measured, never asked again; a set
    with an unmeasured, missing, repeated or foreign question prints incomplete and is never kept."""
    import argparse
    import types

    class Item:
        def __init__(self, qid):
            self.id, self.book, self.question, self.alternate = qid, "book", f"question {qid}", None

        def grade(self, rows):
            return rows == [["5"]]

    def served(rows, level="very_likely_correct"):
        return {"model": "engine", "result": {"rows": rows}, "check": {"level": level}}

    script = {}     # each question's next outcome: a response pair, or an exception

    class Entry:
        timing = {}

        def ask(self, tables, question, active_sheet=None):     # as ServedEntry.ask: the tab the client names
            outcome = script[question.split()[-1]].pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    slots = RuntimeError('connection to server failed: FATAL:  remaining connection slots are reserved for roles with the SUPERUSER attribute')
    items = [Item(qid) for qid in ("ok", "refused", "raised", "served_error", "retry_error", "slots", "no_rows")]
    script.update({"ok": [(served([["5"]]),) * 2],
                   "refused": [dev.UploadRefused("The uploaded workbook has too many cells; maximum is 1000000")],
                   "raised": [KeyError("x"), (served([["5"]]),) * 2],
                   "served_error": [({"model": "engine", "error": "boom"},) * 2, (served([["5"]]),) * 2],
                   "retry_error": [(served([["5"]], "very_likely_wrong"), {"model": "retry", "error": "boom"})],
                   "slots": [slots, (served([["5"]]),) * 2],
                   "no_rows": [(served([], "very_likely_wrong"), served([["5"]]))]})
    saved = {name: getattr(dev, name) for name in ("ServedEntry", "items_of", "reference", "tables_of", "keep_reference")}
    kept = []
    try:
        dev.ServedEntry, dev.items_of, dev.reference = Entry, lambda name, limit: items, lambda name: {}
        dev.tables_of = lambda item, upload=None, unstyled=False: (_ for _ in ()).throw(script[item.id].pop(0)) \
            if isinstance(script[item.id][0], dev.UploadRefused) else []
        dev.keep_reference = lambda name, rows, folder, fields, on: kept.append(len(rows))
        replay = types.SimpleNamespace(used=[])
        queries = types.SimpleNamespace(tokens=[])
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            args = argparse.Namespace(limit=None, ids=None, resume=False, upload=None, unstyled=False, keep=True, kept_on=(None, None))
            first = dev.served_run(["messy"], args, out, replay, queries)["messy"]
            assert (first["whole"], first["errors"], first["missing"]) == (False, 3, 0), first
            assert kept == [], "a set with an error is never kept"
            rows = {row["id"]: row for row in map(json.loads, (out / "messy.served.jsonl").read_text(encoding="utf-8").splitlines())}
            assert rows["refused"]["first"] == dev.REFUSED and rows["slots"]["first"] == dev.ERROR, rows
            assert {qid for qid, row in rows.items() if dev.unmeasured(row)} == {"raised", "served_error", "slots"}
            assert rows["no_rows"]["first"] == dev.ERROR and rows["retry_error"]["final"] == dev.ERROR, "measured, not asked again"
            # a repeated row of a question (a file appended to twice) counts by its last row
            with open(out / "messy.served.jsonl", "a", encoding="utf-8") as sink:
                sink.write(json.dumps({**rows["ok"], "first": dev.ERROR, "final": dev.ERROR, "level": None}) + "\n")
            script["ok"] = [(served([["5"]]),) * 2]
            second = dev.served_run(["messy"], argparse.Namespace(**{**vars(args), "resume": True}), out, replay, queries)["messy"]
            assert (second["whole"], second["errors"], second["missing"], second["n"]) == (True, 0, 0, 7), second
            assert second["first_right"] == 5 and second["final_right"] == 5 and second["first"][dev.REFUSED] == {"n": 1, "right": 0}, second
            assert kept == [7], "a whole set is kept"
            again = [json.loads(line)["id"] for line in (out / "messy.served.jsonl").read_text(encoding="utf-8").splitlines()]
            assert sorted(again) == sorted(item.id for item in items), "each question once"
            assert len(list(out.glob("messy.served.*.prior.jsonl"))) == 1, "the file as it was is kept beside"
            assert all(not outcomes for outcomes in script.values()), script
    finally:
        for name, value in saved.items():
            setattr(dev, name, value)
    answer = {"first": "answer", "final": "answer", "level": "likely_correct"}
    assert dev.whole([{"id": "a", **answer}], [Item("a"), Item("b")])["missing"] == 1
    for rows, field in (([{"id": "a", **answer}, {"id": "a", **answer}], "repeated"), ([{"id": "a", **answer}, {"id": "z", **answer}], "outside")):
        held = dev.whole(rows, [Item("a")])
        assert held[field] == 1 and not held["whole"], held


def test_the_evaluations_vectors_are_kept_by_the_identity_the_engine_serves():
    """The evaluation's vector store was keyed by text alone: a vector read under another task or cut of the text was
    returned as this one's, and a plain replay read a text it lacked live without a word (the 2026-12-15 review). Each
    vector is now kept under engine/program/stock.py vector_identity, each identity apart: another identity's vector is
    never returned, a store written before the identities were kept is read under the identity it was read with, a
    plain replay fails on a vector it lacks (VectorMiss), and a recording run counts the texts it read live."""
    import hashlib
    import sqlite3
    from unittest.mock import patch

    import numpy as np

    from engine import config, llm
    from regress import eval_sets

    def endpoint(texts):     # a vector that depends on the task a text is asked under, as Gemini's does
        return np.stack([np.frombuffer(hashlib.sha256((llm.EMBED_TASK + text).encode()).digest() * 96, dtype=np.float32)[:8]
                         for text in texts])

    with tempfile.TemporaryDirectory() as folder, patch.object(config, "VECTORS", "gemini-embedding-2"), \
            patch.object(config, "VECTORS_DIMENSIONS", 768), patch.object(llm, "EMBED_TRANSPORT", endpoint):
        # a store written by the old code holds one table of vectors by text, read under the first identity
        old = sqlite3.connect(Path(folder) / "gemini-embedding-2-768.sqlite")
        old.execute("CREATE TABLE vectors (text TEXT PRIMARY KEY, vector BLOB NOT NULL)")
        old.execute("INSERT INTO vectors VALUES ('Paris', ?)", (np.full(8, 7, np.float32).tobytes(),))
        old.commit()
        old.close()
        store, replay = eval_sets.VectorStore(Path(folder)), None
        store.install()
        try:
            from engine.program.stock import vector_identity
            assert vector_identity() == eval_sets.VectorStore.FIRST_IDENTITY, vector_identity()
            assert (store(["Paris"]) == 7).all() and store.read_live == 0, "the old table is the first identity's"
            first = store(["Lyon", "Paris", "Lyon"])
            assert store.read_live == 1 and (first[0] == first[2]).all()
            with patch.object(llm, "EMBED_TASK", "task: retrieval | query: "):
                other = store(["Lyon", "Paris"])
                assert store.read_live == 3, "another task's vectors are read, not the first identity's"
                assert not (other[0] == first[0]).all() and not (other[1] == 7).all()
                assert (store(["Lyon"]) == other[0]).all() and store.read_live == 3
            with patch.object(llm, "EMBED_CHARACTERS", 64):
                store(["Lyon"])
                assert store.read_live == 4, "another cut is another identity"
            assert (store(["Lyon", "Paris"])[1] == 7).all() and store.read_live == 4, "each identity keeps its own"
            replay = eval_sets.VectorStore(Path(folder), live=False)
            replay.inner = endpoint
            assert (replay(["Lyon"]) == first[0]).all()
            try:
                replay(["Marseille", "Lyon"])
            except eval_sets.VectorMiss as miss:
                assert "1 texts" in str(miss)
            else:
                raise AssertionError("a plain replay read a vector it lacks live")
            assert replay.read_live == 0
            assert store.db.execute("SELECT COUNT(*) FROM identities").fetchone() == (3,)
        finally:
            store.db.close()
            if replay is not None:
                replay.db.close()


TESTS = [test_a_tab_past_a_limit_is_left_out_and_the_others_are_read,
         test_the_evaluations_vectors_are_kept_by_the_identity_the_engine_serves,
         test_a_tab_past_a_limit_only_by_one_far_cell_is_read_trimmed_to_its_filled_columns,
         test_a_workbook_none_of_whose_tabs_is_read_is_refused_as_the_sidebar_says_it, test_a_hidden_tab_is_not_read,
         test_a_csv_file_past_the_engines_limits_is_refused_as_the_engine_refuses_it,
         test_a_public_set_refuses_the_books_the_engine_refuses,
         test_a_frozen_read_counts_its_errors_by_kind_without_the_sheets_words,
         test_a_resumed_served_read_asks_every_failed_question_again_and_keeps_only_a_whole_set]


def main():
    failed = 0
    for test in TESTS:
        try:
            test()
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {test.__name__}: {exc}")
    print(f"sidebar read: {len(TESTS) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
